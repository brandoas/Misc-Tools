"""Download Canvas submissions and replace student identities with tokens.

    python -m anonymizer            choose a class and assignments, then run
    python -m anonymizer check      choose a class, show which fields Canvas returns
    python -m anonymizer key        show the secret key, to back it up
    python -m anonymizer key import enter a key from another machine
    python -m anonymizer token      store the Canvas token outside .env
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
from collections import Counter
from itertools import chain
from pathlib import Path

import requests

from . import grades, identity
from .canvas import MAX_FILE, Canvas, order_terms
from .process import Result, file_ext, process
from .scrub import Roster
from .store import Store, folder_problem, safe


# --- prompts ---------------------------------------------------------------

def ask(prompt: str) -> str:
    try:
        answer = input(prompt).strip()
    except EOFError:
        answer = "q"
    if answer.lower() in ("q", "quit"):
        raise SystemExit("Stopped.")
    return answer


def parse_choice(text: str, count: int) -> list[int]:
    """Turn "1,3-5" into zero-based positions. Raises ValueError if invalid."""
    picked = []
    for part in text.replace(" ", ",").split(","):
        if not part:
            continue
        low, _, high = part.partition("-")
        for n in range(int(low), int(high or low) + 1):
            if not 1 <= n <= count:
                raise ValueError(n)
            if n - 1 not in picked:
                picked.append(n - 1)
    if not picked:
        raise ValueError("nothing chosen")
    return picked


def choose_course(canvas: Canvas, every: bool) -> dict:
    courses = canvas.courses(every)
    if not courses:
        raise SystemExit("Canvas returned no classes that you teach. Try --all-courses.")
    listed = []
    for term, group in order_terms(courses):
        print(f"\n{term}")
        for c in group:
            listed.append(c)
            print(f"  {len(listed):>3}. {c.get('name')}")
    while True:
        try:
            picked = parse_choice(ask("\nClass number (q to quit): "), len(listed))
            if len(picked) == 1:
                return listed[picked[0]]
        except ValueError:
            pass
        print("Enter one number from the list.")


def choose_assignments(found: list[dict]) -> list[dict]:
    if not found:
        raise SystemExit("This class has no file upload assignments.")
    print("\n    A. All")
    for i, a in enumerate(found, 1):
        due = (a.get("due_at") or "no due date")[:10]
        empty = "" if a.get("has_submitted_submissions", True) else "  (no submissions)"
        print(f"  {i:>3}. {due}  {a['name']}{empty}")
    while True:
        answer = ask("\nAssignments, such as A or 1,3-5 (q to quit): ")
        if answer.lower() in ("a", "all"):
            return found
        try:
            return [found[i] for i in parse_choice(answer, len(found))]
        except ValueError:
            print("Enter A, or numbers from the list.")


def choose_folder(given: str | None) -> Path:
    default = os.getenv("ANONYMIZER_OUTPUT") or str(Path.home() / "anonymizer")
    while True:
        text = given or ask(f"\nFolder for the files [{default}]: ") or default
        path = Path(os.path.expandvars(text.strip('"'))).expanduser().resolve()
        refuse, warn = folder_problem(path)
        if not refuse and warn:
            print(f"Warning: {warn}")
            if ask("Use it anyway? (y/N): ").lower() != "y":
                refuse = "Choose another folder."
        if not refuse:
            try:
                path.mkdir(parents=True, exist_ok=True)
                return path
            except OSError as e:
                refuse = f"That folder cannot be created ({e.strerror})."
        if given:
            raise SystemExit(refuse)
        print(refuse)


# --- key -------------------------------------------------------------------

def get_key() -> bytes:
    stored = identity.load_secret("hmac-key")
    if stored:
        return identity.parse_key(stored)
    print("\nNo secret key on this machine. It decides every student's token.")
    print("  C. Create a new one (first time only)")
    print("  I. Import the one you already use on another machine")
    while True:
        answer = ask("C or I: ").lower()
        if answer == "i":
            return import_key()
        if answer == "c":
            key = identity.new_key()
            identity.save_secret("hmac-key", key)
            print("Key created. Back it up: run 'python -m anonymizer key' and put it "
                  "in your password manager.")
            return identity.parse_key(key)


def import_key() -> bytes:
    text = getpass.getpass("Paste the key (it will not show): ")
    try:
        key = identity.parse_key(text)
    except ValueError as e:
        raise SystemExit(f"Not imported: {e}.") from None
    identity.save_secret("hmac-key", key.hex())
    print(f"Key {identity.key_id(key)} saved.")
    return key


def key_command(action: str | None) -> None:
    stored = identity.load_secret("hmac-key")
    if action == "import":
        if stored and ask("This replaces the current key, and every token will change. "
                          "Type REPLACE to go on: ") != "REPLACE":
            raise SystemExit("Nothing changed.")
        import_key()
    elif stored:
        print(f"Key {identity.key_id(identity.parse_key(stored))}. "
              f"Anyone who has this can identify students:\n\n{stored}")
    else:
        print("No key yet. One is created on the first run.")


# --- the run ---------------------------------------------------------------

def describe_fields(users: list[dict], students) -> None:
    """Say what Canvas returned, without showing anyone's data."""
    seen = Counter(k for u in users for k, v in u.items() if v)
    print(f"\n{len(users)} students in the class, including any who dropped")
    for f, label in (("login_id", "login"), ("email", "email"),
                     ("sis_user_id", "SIS ID"), ("short_name", "display name")):
        print(f"  {label:<13}{seen[f]} of {len(users)}" if seen[f]
              else f"  {label:<13}not visible to your account")
    print(f"  {'OhioID found':<13}{sum(bool(p.ohio_id) for p in students)} of {len(users)}")


def co_owners(subs: list[dict], people: dict) -> dict[int, list]:
    """For a group submission, everyone in the group owns the same file."""
    shared: dict = {}
    for s in subs:
        keys = {("file", a["id"]) for a in s.get("attachments") or []}
        group = (s.get("group") or {}).get("id")
        if group:
            keys.add(("group", group))
        for k in keys:
            shared.setdefault(k, set()).add(s["user_id"])
    out = {}
    for s in subs:
        ids = {s["user_id"]}
        for members in shared.values():
            if s["user_id"] in members:
                ids |= members
        out[s["user_id"]] = [people[i] for i in sorted(ids) if i in people]
    return out


def fetch(canvas: Canvas, attachment: dict, matcher) -> Result:
    name = attachment.get("filename") or attachment.get("display_name") or ""
    if (attachment.get("size") or 0) > MAX_FILE:
        return Result(False, ".txt", b"Larger than 250 MB. Not downloaded.\n",
                      reasons=["larger than 250 MB, not downloaded"])
    try:
        data = canvas.download(attachment)
    except (requests.RequestException, KeyError):
        return Result(False, ".txt", b"The download failed.\n", reasons=["download failed"])
    return process(data, name, matcher)


def run(args) -> None:
    canvas = Canvas()
    course = choose_course(canvas, args.all_courses)
    users, staff_users = canvas.people(course["id"])

    if args.command == "check":
        describe_fields(users, [identity.make_person(u, None) for u in users])
        return

    chosen = choose_assignments(canvas.assignments(course["id"]))
    store = Store(choose_folder(args.out))
    key = get_key()
    kid = identity.key_id(key)
    if store.key_conflict(kid):
        raise SystemExit("The mapping in that folder was made with a different key, so tokens "
                         "would not match. Import the original key, or use a new folder.")

    people = {u["id"]: identity.make_person(u, key) for u in users}
    describe_fields(users, people.values())
    if not any(p.ohio_id for p in people.values()):
        raise SystemExit("Canvas returned no OhioIDs, so no tokens can be made.")

    # Read every submission before scrubbing any. Somebody who has left the
    # roster completely can still be named in a classmate's file.
    work = []
    for a in chosen:
        subs = [s for s in canvas.submissions(course["id"], a["id"])
                if s.get("attachments") or grades.has_feedback(s)]
        for s in subs:
            if s["user_id"] not in people and (s.get("user") or {}).get("name") != "Test Student":
                user = {**(s.get("user") or {}), "id": s["user_id"]}
                people[s["user_id"]] = identity.make_person(user, key)
        work.append((a, [s for s in subs if s["user_id"] in people]))

    students = list(people.values())
    roster = Roster(students, [identity.make_person(u, None) for u in staff_users])
    everyone = roster.matcher(students)
    store.save_mapping(students, kid)

    staff = {u["id"] for u in staff_users}
    totals = Counter()
    course_name = safe(f"{course.get('name')} ({course['id']})", 80)
    for a, subs in work:
        with_files = sum(bool(s.get("attachments")) for s in subs)
        graded = sum(grades.has_feedback(s) for s in subs)
        print(f"\n{a['name']}: {with_files} with files, {graded} with grades or comments")
        # An assignment can be named for a student, as in a makeup exam.
        title = everyone.scrub(a["name"])
        out = store.assignment(course_name, f"{safe(title)} ({a['id']})")
        owners = co_owners(subs, people)
        for s in subs:
            person = people[s["user_id"]]
            folder = person.token or f"no-ohioid-{person.canvas_id}"
            matcher = roster.matcher(owners[s["user_id"]])
            results = ((f"{n:02}", fetch(canvas, att, matcher))
                       for n, att in enumerate(s.get("attachments") or [], 1))
            if grades.has_feedback(s):
                results = chain(results, [("grade", grades.build(
                    a, title, s, person, people, staff, matcher))])
            for name, result in results:
                if not person.token:
                    result.released = False
                    result.reasons.append("no OhioID, so no token")
                out.add(folder, name, result)
                totals[result.released] += 1
                state = "released" if result.released else "NEEDS REVIEW"
                print(f"  {folder}  {name + result.ext:<11} {state}"
                      + (f": {'; '.join(result.reasons)}" if result.reasons else ""))

    print(f"\n{totals[True]} released, {totals[False]} need review")
    print(f"Files:   {store.base / 'released'}")
    print(f"Private: {store.mapping.parent}  (mapping and held files, do not share)")


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="anonymizer", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", nargs="?", default="run",
                        choices=["run", "check", "key", "token"])
    parser.add_argument("action", nargs="?", choices=["import"])
    parser.add_argument("--out", help="output folder, instead of being asked")
    parser.add_argument("--all-courses", action="store_true",
                        help="also list concluded and unpublished classes")
    args = parser.parse_args()
    # A name in some other script should not stop the run on a Windows console.
    sys.stdout.reconfigure(errors="replace")
    try:
        if args.command == "key":
            key_command(args.action)
        elif args.command == "token":
            identity.save_secret("canvas-token",
                                 getpass.getpass("Canvas token (it will not show): ").strip())
            print("Saved. It is used ahead of the one in .env.")
        else:
            run(args)
    except KeyboardInterrupt:
        raise SystemExit("\nStopped.") from None
    except requests.HTTPError as e:
        code = e.response.status_code
        hint = " Check the token in .env." if code == 401 else ""
        raise SystemExit(f"Canvas refused the request (HTTP {code}).{hint}") from None
    except requests.RequestException as e:
        raise SystemExit(f"Could not reach Canvas ({type(e).__name__}).") from None


if __name__ == "__main__":
    main()
