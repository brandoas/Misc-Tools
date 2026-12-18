"""Every student here is invented."""

import io
import json
import zipfile
from datetime import datetime, timezone

import pymupdf as fitz
import pytest
from PIL import Image

from anonymizer import __main__ as cli
from anonymizer import grades, identity
from anonymizer.canvas import order_terms
from anonymizer.process import process
from anonymizer.scrub import Roster
from anonymizer.store import PRIVATE, folder_problem

KEY = identity.parse_key("ab" * 32)


def user(id, name, login, **kw):
    first, last = name.split(" ", 1)
    return {"id": id, "name": name, "sortable_name": f"{last}, {first}",
            "short_name": name, "login_id": login, **kw}


JOHN = user(101, "Jonathan Zimmer", "jz123456@ohio.edu",
            email="jonathan.zimmer@ohio.edu", sis_user_id="P001234567")
PRIYA = user(102, "Priya O'Brien", "PO654321")
WILL = user(103, "Will Page", "wp111222")
PROF = {"id": 900, "name": "Priya Instructor", "sortable_name": "Instructor, Priya"}


@pytest.fixture
def people():
    return [identity.make_person(u, KEY) for u in (JOHN, PRIYA, WILL)]


@pytest.fixture
def roster(people):
    return Roster(people, [identity.make_person(PROF, None)])


@pytest.fixture
def m(roster, people):
    return roster.matcher([people[0]])


def png(size=(300, 200)):
    buf = io.BytesIO()
    Image.new("RGB", size, "red").save(buf, "PNG")
    return buf.getvalue()


# --- identity ---

def test_same_student_same_token():
    ids = [identity.normalize_id(x) for x in ("AB123456", "ab123456", " ab123456@ohio.edu")]
    assert set(ids) == {"ab123456"}
    assert identity.make_token(KEY, "ab123456") == identity.make_token(KEY, "ab123456")
    assert identity.TOKEN.fullmatch(identity.make_token(KEY, "ab123456"))


def test_other_key_other_token():
    other = identity.parse_key("cd" * 32)
    assert identity.make_token(KEY, "ab123456") != identity.make_token(other, "ab123456")


def test_no_ohio_id_means_no_token():
    p = identity.make_person({"id": 1, "name": "A Bee", "login_id": "someone"}, KEY)
    assert p.token is None


# --- text ---

@pytest.mark.parametrize("text", [
    "Jonathan Zimmer", "ZIMMER, JONATHAN", "Jonathan Q. Zimmer", "jonathan.zimmer@ohio.edu",
    "jz123456", "JZ123456@ohio.edu", "P001234567", "jonathanzimmer", "jzimmer",
    "Zimmer", "jonathan", "/home/jonathan/lab", "JonathanLab3", "zimmer-pc",
    "https://ohio.instructure.com/users/101",
])
def test_own_identifiers(m, people, text):
    out = m.scrub(f"see {text} here")
    assert people[0].token in out
    assert not any(x in out.lower() for x in ("zimmer", "jonathan", "jz123456", "1234567"))
    assert not m.leaks(out)


def test_classmate_gets_own_token(m, people):
    assert m.scrub("with Priya O’Brien and will page") == \
        f"with {people[1].token} and {people[2].token}"


def test_lone_classmate_is_reported_not_changed(m, people):
    text = "Priya helped. Page 3. I will ping."
    assert m.scrub(text) == text
    clear, weak = m.mentions(text)
    assert clear == {people[1].token} and weak == {people[2].token}


def test_instructor_name_is_not_a_classmate(m):
    assert m.mentions("Instructor: Priya Instructor") == (set(), set())


def test_common_word_name(roster, people):
    m = roster.matcher([people[2]])
    assert m.scrub("I will route. Will did it. will@vm:~$") == \
        f"I will route. {people[2].token} did it. {people[2].token}@vm:~$"


def test_generic_and_network_data(m):
    assert m.scrub("call 740-593-1234 or x@gmail.com, 123-45-6789") == \
        "call [PHONE] or [EMAIL], [SSN]"
    net = "132.235.204.192/26 via 10.0.0.1 00:1a:2b:3c:4d:5e fe80::1 admin@example.com"
    assert m.scrub(net) == net


def test_group_members_with_the_same_first_name():
    a = identity.make_person(user(1, "Dana Alvarez", "da000001"), KEY)
    b = identity.make_person(user(2, "Dana Kowalski", "dk000002"), KEY)
    m = Roster([a, b]).matcher([a, b])
    assert m.scrub("Dana and Kowalski") == f"[STUDENT] and {b.token}"


# --- files ---

def make_docx():
    import docx
    d = docx.Document()
    d.core_properties.author = "Jonathan Zimmer"
    p = d.add_paragraph("By ")
    p.add_run("Jona").bold = True
    p.add_run("than Zim")
    p.add_run("mer for class")
    d.add_table(1, 1).cell(0, 0).text = "jz123456"
    d.sections[0].header.paragraphs[0].text = "Zimmer header"
    d.add_picture(io.BytesIO(png()))
    d.add_comment(d.paragraphs[0].runs[0], "nice", author="Jonny Z", initials="JZ")
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def test_docx(m, people):
    import docx
    r = process(make_docx(), "Zimmer.docx", m)
    assert r.released, r.reasons
    d = docx.Document(io.BytesIO(r.data))
    assert d.paragraphs[0].text == f"By {people[0].token} for class"
    assert d.tables[0].cell(0, 0).text == people[0].token
    with zipfile.ZipFile(io.BytesIO(r.data)) as z:
        blob = b"".join(z.read(n) for n in z.namelist())
        media = [z.read(n) for n in z.namelist() if "media/" in n]
    assert media and Image.open(io.BytesIO(media[0])).size == (64, 64)
    for bad in (b"Zimmer", b"Jona", b"Jonny", b"jz123456"):
        assert bad not in blob


def test_docx_with_emf_still_opens(m):
    import docx
    src = zipfile.ZipFile(io.BytesIO(make_docx()))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n in src.namelist():
            body = src.read(n)
            if n.endswith((".rels", "Types].xml")):
                body = body.replace(b"image1.png", b"image1.emf").replace(
                    b'Extension="png" ContentType="image/png"',
                    b'Extension="emf" ContentType="image/x-emf"')
            z.writestr(n.replace("image1.png", "image1.emf"), body)
    r = process(buf.getvalue(), "a.docx", m)
    assert r.released, r.reasons
    d = docx.Document(io.BytesIO(r.data))
    assert any(p.partname.endswith("image1.emf.png") for p in d.part.package.iter_parts())


def test_xlsx(m, people):
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Zimmer"
    ws["A1"], ws["B1"], ws["C1"] = "Jonathan", "Zimmer", 42
    wb.create_sheet("Sum")["A1"] = "=Zimmer!C1*2"
    buf = io.BytesIO()
    wb.save(buf)
    r = process(buf.getvalue(), "x.xlsx", m)
    assert r.released, r.reasons
    out = openpyxl.load_workbook(io.BytesIO(r.data))
    t = people[0].token
    assert out.sheetnames == [t, "Sum"]
    assert [c.value for c in out[t][1]] == [t, t, 42]
    assert out["Sum"]["A1"].value == f"={t}!C1*2"


def test_pptx(m, people):
    import pptx
    p = pptx.Presentation()
    s = p.slides.add_slide(p.slide_layouts[0])
    s.shapes.title.text = "Lab by Jonathan Zimmer"
    s.notes_slide.notes_text_frame.text = "Zimmer speaks"
    buf = io.BytesIO()
    p.save(buf)
    r = process(buf.getvalue(), "x.pptx", m)
    assert r.released, r.reasons
    s = pptx.Presentation(io.BytesIO(r.data)).slides[0]
    assert s.shapes.title.text == f"Lab by {people[0].token}"
    assert s.notes_slide.notes_text_frame.text == f"{people[0].token} speaks"


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_pdf(m, people, rotation):
    d = fitz.open()
    page = d.new_page()
    page.insert_text((72, 60), "line above stays")
    page.insert_text((72, 72), "By Jonathan Zimmer for class")
    page.insert_text((72, 84), "line below stays")
    page.insert_image(fitz.Rect(72, 200, 372, 400), stream=png())
    page.add_text_annot((300, 72), "note from Zimmer")
    page.insert_link({"kind": fitz.LINK_URI, "from": fitz.Rect(0, 0, 9, 9),
                      "uri": "mailto:jz123456@ohio.edu"})
    page.set_rotation(rotation)
    d.set_metadata({"author": "Jonathan Zimmer"})
    d.set_toc([[1, "Zimmer intro", 1]])
    r = process(d.tobytes(), "x.pdf", m)
    assert r.released, r.reasons
    out = fitz.open(stream=r.data)
    text = out[0].get_text()
    assert people[0].token in text
    for kept in ("line above stays", "line below stays", "for class"):
        assert kept in text
    assert "Zimmer" not in text and not out.metadata["author"]
    assert not out[0].get_links()
    assert all(i["width"] <= 64 for i in out[0].get_image_info())


def test_notebook_and_code(m, people):
    nb = {"cells": [{"source": ["# Zimmer\n"], "outputs": [{"data": {"image/png": "AAAA"}}]}]}
    r = process(json.dumps(nb).encode(), "a.ipynb", m)
    cell = json.loads(r.data)["cells"][0]
    assert cell["source"] == [f"# {people[0].token}\n"]
    assert cell["outputs"][0]["data"]["image/png"] == ""
    assert process("# café Zimmer".encode("cp1252"), "a.py", m).data.decode() == \
        f"# café {people[0].token}"


def make_zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n, b in files.items():
            z.writestr(n, b)
    return buf.getvalue()


def test_zip(m, people):
    r = process(make_zip({"Zimmer/a.txt": b"jz123456", "../../evil.txt": b"x",
                          ".git/config": b"Zimmer", "s.jpg": png()}), "z.zip", m)
    assert r.released, r.reasons
    z = zipfile.ZipFile(io.BytesIO(r.data))
    assert set(z.namelist()) == {f"{people[0].token}/a.txt", "evil.txt", "s.png"}


@pytest.mark.parametrize("name,data", [
    ("lab.pkt", b"\x01\x02"), ("old.doc", b"\xd0\xcf"), ("bad.docx", b"nope"),
    ("bad.pdf", b"nope"), ("fake.txt", b"a\0b"), ("z.zip", make_zip({"a.pcap": b"1"})),
])
def test_unreadable_is_held(m, name, data):
    r = process(data, name, m)
    assert not r.released and not r.scrubbed and r.reasons


def test_embedded_name_is_held(m):
    assert not process(b"host=mylabzimmerbox", "a.txt", m).released


def test_name_after_an_escape(m, people):
    t = people[0].token
    assert m.scrub(r'print("\nZimmer\tJonathan")') == rf'print("\n{t}\t{t}")'


# --- grades ---

RUBRIC = {"id": 50, "name": "Lab 1", "points_possible": 10, "rubric": [
    {"id": "_1", "description": "Page layout", "long_description": "", "points": 6,
     "ratings": [{"id": "r1", "description": "Full", "points": 6},
                 {"id": "r2", "description": "Partial", "points": 3}]},
    {"id": "_2", "description": "Config", "points": 4, "ratings": []}]}


def grade(people, owner, sub, staff=(900,)):
    everyone = {p.canvas_id: p for p in people}
    m = Roster(people, [identity.make_person(PROF, None)]).matcher([owner])
    r = grades.build(RUBRIC, "Lab 1", sub, owner, everyone, set(staff), m)
    return r, json.loads(r.data)


def test_grade(people):
    john, priya, will = people
    r, g = grade(people, will, {
        "score": 3, "late": True, "grade_matches_current_submission": False,
        "rubric_assessment": {
            "_1": {"rating_id": "r2", "points": 3, "comments": "Nice.\nWill, label it"},
            "_gone": {"points": 1, "comments": "old"}},
        "submission_comments": [
            {"author_id": 900, "author_name": "Priya Instructor", "comment": "Hi Will Page"},
            {"author_id": 103, "author_name": "Will Page", "comment": "I worked with Jonathan Zimmer"},
            {"author_id": 555, "author_name": "Someone", "comment": "ok", "attachments": [{}]}]})
    assert r.released, r.reasons
    first, second, gone = g["rubric"]
    assert (first["criterion"], first["rating"], first["points"], first["points_possible"]) == \
        ("Page layout", "Partial", 3, 6)
    assert first["comment"] == f"Nice.\n{will.token}, label it"
    assert second["points"] is None and gone["comment"] == "old"
    assert [c["author"] for c in g["comments"]] == ["Instructor", will.token, "Unknown"]
    assert g["comments"][0]["text"] == f"Hi {will.token}"
    assert g["comments"][1]["text"] == f"I worked with {john.token}"
    assert g["comments"][2]["attachments_not_downloaded"] == 1
    assert g["student"] == will.token and g["late"] and g["resubmitted_since_grading"]
    assert b"Someone" not in r.data and b"Instructor\"" in r.data and b"Priya" not in r.data


def test_grade_naming_a_classmate_is_held(people):
    r, _ = grade(people, people[0], {"score": 0, "submission_comments": [
        {"author_id": 900, "comment": "Same output as Priya"}]})
    assert not r.released and r.scrubbed


def test_zero_is_a_grade():
    assert grades.has_feedback({"score": 0})
    assert not grades.has_feedback({"score": None, "submission_comments": []})


# --- the whole run ---

def test_term_order():
    def c(n, s, e):
        return {"name": n, "term": {"id": n, "name": n, "start_at": s, "end_at": e}}
    cs = [c("Spring27", "2027-01-11T00:00:00Z", "2027-05-01T00:00:00Z"),
          c("Summer26", "2026-05-11T00:00:00Z", "2026-08-01T00:00:00Z"),
          c("Fall26", "2026-08-24T00:00:00Z", "2026-12-12T00:00:00Z"),
          {"name": "Sandbox", "term": {"id": 1, "name": "Default"}}]
    for day in (datetime(2026, 10, 1, tzinfo=timezone.utc), datetime(2026, 12, 15, tzinfo=timezone.utc)):
        assert [t for t, _ in order_terms(cs, day)] == \
            ["Fall26  (current)", "Spring27", "Summer26", "Default"]


def test_choices():
    assert cli.parse_choice("1, 3-5", 5) == [0, 2, 3, 4]
    for bad in ("", "0", "6", "x"):
        with pytest.raises(ValueError):
            cli.parse_choice(bad, 5)


def test_git_folder_is_refused(tmp_path):
    (tmp_path / ".git").mkdir()
    assert folder_problem(tmp_path / "out")[0]


class FakeCanvas:
    files = {1: b"by Zimmer", 2: b"by Zimmer, thanks Priya", 3: b"\x01", 4: b"group: Zimmer, Priya",
             5: b"by Ghost Person"}

    def courses(self, every):
        return [{"id": 7, "name": "ITS 1", "term": {"id": 1, "name": "Fall"}}]

    def people(self, course):
        return [JOHN, PRIYA, WILL], [PROF]

    def assignments(self, course):
        return [{"id": 50, "name": "Lab 1"}, {"id": 51, "name": "Makeup for Zimmer"}]

    def submissions(self, course, a):
        def s(uid, *atts, **kw):
            return {"user_id": uid, "attachments":
                    [{"id": i, "filename": n, "url": ""} for i, n in atts], **kw}
        if a == 51:
            return [s(101, (4, "g.txt")), s(102, (4, "g.txt")),
                    s(999, (5, "x.txt"), user={"id": 999, "name": "Ghost Person"})]
        return [s(101, (1, "a.txt"), (2, "b.txt"), (3, "c.pkt"), score=9,
                  submission_comments=[{"author_id": 900, "comment": "Good, Zimmer"}]),
                {"user_id": 102, "score": 0}, {"user_id": 103}]

    def download(self, att):
        return self.files[att["id"]]


def test_run(tmp_path, monkeypatch, capsys):
    answers = iter(["1", "A", str(tmp_path / "out")])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    monkeypatch.setattr(cli, "Canvas", FakeCanvas)
    monkeypatch.setattr(identity, "load_secret", lambda n: KEY.hex())
    monkeypatch.setattr("sys.argv", ["anonymizer"])
    cli.main()
    out = tmp_path / "out"
    john = identity.make_token(KEY, "jz123456")

    released = out / "released"
    files = {p.name for p in released.rglob("*") if p.is_file() and p.parent.name == john}
    assert files == {"01.txt", "grade.json"}
    graded = {p.parent.name for p in released.rglob("grade.json")}
    assert graded == {john, identity.make_token(KEY, "po654321")}
    for p in released.rglob("*"):
        assert "Zimmer" not in str(p.relative_to(released))
        if p.is_file():
            body = p.read_text("utf-8-sig")
            assert not any(x in body for x in ("Zimmer", "Priya", "Ghost", "jz123456"))

    held = {p.name for p in (out / PRIVATE / "needs-review").rglob("*") if p.is_file()}
    assert held == {"02-SCRUBBED.txt", "03-ORIGINAL.pkt", "01-SCRUBBED.txt"}
    mapping = (out / PRIVATE / "mapping.csv").read_text("utf-8-sig")
    assert john in mapping and "jz123456" in mapping and "Jonathan Zimmer" in mapping
    printed = capsys.readouterr().out
    assert "Jonathan" not in printed and "jz123456" not in printed

    # Second run: a file that is now held must leave the released folder.
    monkeypatch.setitem(FakeCanvas.files, 1, b"thanks Priya")
    answers = iter(["1", "1", str(out)])
    cli.main()
    assert not (released / "ITS 1 (7)" / "Lab 1 (50)" / john / "01.txt").exists()

    # A different key must not be mixed into the same mapping.
    monkeypatch.setattr(identity, "load_secret", lambda n: "cd" * 32)
    answers = iter(["1", "1", str(out)])
    with pytest.raises(SystemExit, match="different key"):
        cli.main()
