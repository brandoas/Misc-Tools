"""Scrub one file, then check the result independently.

Everything happens in memory. An original reaches the disk only if it has to
be held for review.
"""

from __future__ import annotations

import io
import json
import posixpath
import re
import zipfile
from dataclasses import dataclass, field

from . import office, pdf
from .errors import Hold

TEXT = set("""
.txt .md .rst .log .csv .tsv .json .jsonl .xml .html .htm .css .js .mjs .ts .tsx
.jsx .py .ps1 .psm1 .psd1 .sh .bash .bat .cmd .c .h .cpp .hpp .cs .java .go .rs
.rb .php .pl .r .m .swift .kt .sql .yml .yaml .toml .ini .cfg .conf .config .cnf
.tf .tfvars .hcl .properties .gns3 .zone .db-zone .service .rules .gitignore
.dockerfile .tex .srt .vtt
""".split())
IMAGES = set(office.IMAGE_FORMATS) | office.OTHER_IMAGES | {".svg", ".heif", ".avif"}
JUNK = re.compile(r"(^|/)(__MACOSX|\.git|\.vs|\.idea|__pycache__|node_modules)(/|$)"
                  r"|(^|/)(\.DS_Store|Thumbs\.db|desktop\.ini|~\$[^/]*)$", re.I)
DATA_IMAGE = re.compile(r"data:image/[\w.+-]+;base64,[A-Za-z0-9+/=\s]+")
NO_IMAGE = "data:,image-removed"


@dataclass
class Result:
    released: bool
    ext: str
    data: bytes
    scrubbed: bool = True           # False when data is still the original
    reasons: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


# --- plain text and notebooks ----------------------------------------------

def _decode(data: bytes) -> tuple[str, str]:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16"), "utf-16"
    if b"\0" in data:
        raise Hold("has a text extension but is not text")
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return data.decode("cp1252", "replace"), "utf-8"


def _text(data: bytes, m) -> bytes:
    text, encoding = _decode(data)
    return m.scrub(DATA_IMAGE.sub(NO_IMAGE, text)).encode(encoding)


def _notebook(data: bytes, m) -> bytes:
    def walk(v):
        if isinstance(v, dict):
            return {m.scrub(k): "" if k.startswith("image/") else walk(x)
                    for k, x in v.items()}
        if isinstance(v, list):
            return [walk(x) for x in v]
        return m.scrub(DATA_IMAGE.sub(NO_IMAGE, v)) if isinstance(v, str) else v
    try:
        book = json.loads(data)
    except ValueError:
        raise Hold("not a valid notebook") from None
    return json.dumps(walk(book), indent=1, ensure_ascii=False).encode("utf-8")


# --- zips ------------------------------------------------------------------

def _entries(data: bytes):
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise Hold("not a valid zip") from None
    infos = [i for i in z.infolist() if not i.is_dir()]
    if sum(i.file_size for i in infos) > office.MAX_UNPACKED or len(infos) > 5000:
        raise Hold("zip is too large to unpack safely")
    if any(i.flag_bits & 1 for i in infos):
        raise Hold("zip is password protected")
    return z, infos


def _zip(data: bytes, m, notes: list[str], depth: int) -> bytes:
    if depth > 3:
        raise Hold("zips nested too deeply")
    z, infos = _entries(data)
    buf, used = io.BytesIO(), set()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as out:
        for info in infos:
            name = info.filename.replace("\\", "/")
            if JUNK.search(name):
                notes.append("hidden or generated files dropped from zip")
                continue
            ext = file_ext(name)
            try:
                body, new_ext = _scrub(z.read(info), ext, m, notes, depth + 1)
            except Hold as e:
                raise Hold(f"zip holds a {ext or 'typeless'} file: {e}") from None
            stem = name[:len(name) - len(ext)] if ext else name
            parts = [p for p in m.scrub(stem).split("/") if p not in ("", ".", "..")]
            base = "/".join(parts).replace(":", "_") or "file"
            final, n = base + new_ext, 2
            while final.lower() in used:
                final, n = f"{base}-{n}{new_ext}", n + 1
            used.add(final.lower())
            entry = zipfile.ZipInfo(final)
            entry.compress_type = zipfile.ZIP_DEFLATED
            out.writestr(entry, body)
    return buf.getvalue()


# --- one file --------------------------------------------------------------

def file_ext(name: str) -> str:
    base = posixpath.basename(name.replace("\\", "/"))
    ext = posixpath.splitext(base)[1].lower()
    if not ext and base.lower() in ("dockerfile", "makefile", "readme", ".gitignore", "license"):
        return ""
    # An odd extension can itself be a name, as in "lab.johnsmith".
    return ext if re.fullmatch(r"\.[a-z0-9]{1,10}(-zone)?", ext) else ""


def _scrub(data: bytes, ext: str, m, notes: list[str], depth: int = 0) -> tuple[bytes, str]:
    if ext in office.EXTENSIONS:
        return office.scrub(data, m), ext
    if ext == ".pdf":
        return pdf.scrub(data, m), ext
    if ext in IMAGES:
        notes.append("image removed")
        return office.blank_image(".png"), ".png"
    if ext == ".zip":
        return _zip(data, m, notes, depth), ext
    if ext == ".ipynb":
        return _notebook(data, m), ext
    if ext in TEXT or ext == "":
        return _text(data, m), ext
    raise Hold("a file type that cannot be checked")


def _extract(data: bytes, ext: str) -> tuple[list[str], list[str]]:
    if ext in office.EXTENSIONS:
        return office.extract(data)
    if ext == ".pdf":
        return pdf.extract(data)
    if ext == ".zip":
        z, infos = _entries(data)
        text, structure = [i.filename for i in infos], []
        for i in infos:
            t, s = _extract(z.read(i), file_ext(i.filename))
            text += t
            structure += s
        return text, structure
    if ext in IMAGES:
        if data != office.blank_image(ext):
            raise Hold("an image was not removed")
        return [], []
    return [_decode(data)[0]], []


def inspect(result: Result, text: list[str], structure: list[str], m) -> Result:
    """Search scrubbed text again, and hold the file if anything turns up."""
    if any(m.leaks(t) for t in text) or any(m.leaks(s, True) for s in structure):
        result.reasons.append("an identifier of the student may remain")
    clear, weak = m.mentions("\n".join(text))
    if clear:
        result.reasons.append("first or last name alone, possibly of "
                              + " ".join(sorted(clear)))
    if weak - clear:
        result.notes.append("common word that is also a name, of "
                            + " ".join(sorted(weak - clear)))
    result.released = not result.reasons
    return result


def process(data: bytes, filename: str, m) -> Result:
    ext = file_ext(filename)
    notes: list[str] = []
    try:
        clean, new_ext = _scrub(data, ext, m, notes)
    except Hold as e:
        return Result(False, ext, data, scrubbed=False, reasons=[str(e)])
    except Exception as e:      # the message could quote the file, so type only
        return Result(False, ext, data, scrubbed=False,
                      reasons=[f"could not be processed ({type(e).__name__})"])

    result = Result(True, new_ext, clean, notes=sorted(set(notes)))
    try:
        text, structure = _extract(clean, new_ext)
    except Hold as e:
        result.reasons.append(str(e))
    except Exception as e:
        result.reasons.append(f"could not be checked afterwards ({type(e).__name__})")
    else:
        inspect(result, text, structure, m)
        if new_ext == ".pdf" and not "".join(text).strip():
            result.notes.append("no text, probably a scan whose images were removed")
    result.released = not result.reasons
    return result
