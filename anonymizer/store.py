"""Where results go.

    <folder you choose>/
        released/<course>/<assignment>/S_XXXXXXXXXX/01.docx    safe to use
        released/<course>/<assignment>/S_XXXXXXXXXX/grade.json  score, rubric, comments
        released/<course>/<assignment>/report.csv              tokens only
        PRIVATE-do-not-share/mapping.csv                       student to token
        PRIVATE-do-not-share/needs-review/...                  may name students
"""

from __future__ import annotations

import csv
import os
import re
from pathlib import Path

from .identity import Person

PRIVATE = "PRIVATE-do-not-share"
MAPPING = ["token", "ohio_id", "name", "email", "canvas_user_id", "key_id"]
REPORT = ["token", "status", "file", "reasons", "notes"]


def safe(name: str, limit: int = 60) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)
    return re.sub(r"\s+", " ", name).strip(" .")[:limit].strip(" .") or "untitled"


def folder_problem(path: Path) -> tuple[str | None, str | None]:
    """(reason to refuse, reason to warn) for a proposed output folder."""
    for d in (path, *path.parents):
        if (d / ".git").exists():
            return "That is inside a Git repository, where student data could be committed.", None
    if any(re.match(r"onedrive|dropbox|google ?drive|icloud", p, re.I) for p in path.parts):
        return None, "That folder syncs to the cloud, and would include the student mapping."
    return None, None


def _read(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def _write(path: Path, fields: list[str], rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fields)
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)


class Store:
    def __init__(self, base: Path):
        self.base = base
        self.mapping = base / PRIVATE / "mapping.csv"

    def key_conflict(self, key_id: str) -> bool:
        """Was the saved mapping made with some other key?"""
        return any(r["key_id"] != key_id for r in _read(self.mapping))

    def save_mapping(self, students: list[Person], key_id: str) -> None:
        rows = {r["ohio_id"]: r for r in _read(self.mapping)}
        for p in students:
            if p.token:
                rows[p.ohio_id] = {
                    "token": p.token, "ohio_id": p.ohio_id, "name": p.name,
                    "email": " ".join(sorted(p.emails)),
                    "canvas_user_id": p.canvas_id, "key_id": key_id}
        tokens = [r["token"] for r in rows.values()]
        if len(set(tokens)) != len(tokens):
            raise SystemExit("Two students share a token. Stopping; nothing was released.")
        _write(self.mapping, MAPPING, sorted(rows.values(), key=lambda r: r["ohio_id"]))

    def assignment(self, course: str, assignment: str) -> "Assignment":
        return Assignment(self.base, Path(course) / assignment)


class Assignment:
    def __init__(self, base: Path, rel: Path):
        self.released = base / "released" / rel
        self.review = base / PRIVATE / "needs-review" / rel
        self.report = self.released / "report.csv"
        self.rows: list[dict] = []
        # A rerun removes what the last run wrote, and nothing else. Otherwise a
        # file that is held this time would still be sitting in released.
        for row in _read(self.report):
            root = self.released if row["status"] == "released" else self.review
            old = (root / row["file"]).resolve()
            if row["file"] and old.is_relative_to(root.resolve()):
                old.unlink(missing_ok=True)

    def add(self, folder: str, name: str, result) -> None:
        tag = "" if result.released else "-SCRUBBED" if result.scrubbed else "-ORIGINAL"
        rel = Path(folder) / f"{name}{tag}{result.ext}"
        target = (self.released if result.released else self.review) / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(result.data)
        self.note(folder, "released" if result.released else "needs-review",
                  rel.as_posix(), result.reasons, result.notes)

    def note(self, folder, status, file="", reasons=(), notes=()) -> None:
        self.rows.append({"token": folder, "status": status, "file": file,
                          "reasons": "; ".join(reasons), "notes": "; ".join(notes)})
        # Written every time, so an interrupted run can still be cleaned up.
        _write(self.report, REPORT, self.rows)
