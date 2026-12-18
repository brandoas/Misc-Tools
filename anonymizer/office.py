"""Scrub Word, Excel and PowerPoint files.

All three are zips of XML, so this works on the XML directly. That reaches
headers, footnotes, comments, tracked changes, text boxes, charts and speaker
notes, which the usual document libraries skip over.
"""

from __future__ import annotations

import io
import posixpath
import re
import zipfile

from lxml import etree
from PIL import Image

from .errors import Hold

EXTENSIONS = {".docx", ".dotx", ".xlsx", ".xltx", ".pptx", ".potx", ".ppsx"}
MAX_UNPACKED = 1024 * 1024 * 1024

IMAGE_FORMATS = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".jfif": "JPEG",
                 ".gif": "GIF", ".bmp": "BMP", ".tif": "TIFF", ".tiff": "TIFF"}
#: Formats we cannot write a blank of. The part becomes a PNG instead.
OTHER_IMAGES = {".emf", ".wmf", ".wdp", ".hdp", ".webp", ".heic", ".ico", ".emz", ".wmz",
                ".pict", ".pct"}
BLANK_SVG = (b'<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64">'
             b'<rect width="64" height="64" fill="#d9d9d9"/></svg>')
HARMLESS = {".odttf", ".fntdata", ".ttf", ".otf"}
XML = {".xml", ".rels", ".vml"}

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
S = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
PARAGRAPHS = {f"{{{W}}}p", f"{{{A}}}p", f"{{{S}}}si", f"{{{S}}}is", f"{{{S}}}text"}
RUN_TEXT = {"t", "delText", "instrText", "delInstrText"}
BREAKS = {"tab": "\t", "br": "\n", "cr": "\n"}

#: Attributes a person typed or can see. The rest are structure, where
#: replacing a word such as "Green" or "Center" would corrupt the file.
VISIBLE = {"descr", "title", "tooltip", "instr", "alt", "url"}
NAMED = {"sheet", "table", "tableColumn", "cNvPr", "docPr", "definedName"}
AUTHORS = {"author", "userName", "lastEditedBy"}


def blank_image(ext: str) -> bytes:
    if ext == ".svg":
        return BLANK_SVG
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (217, 217, 217)).save(buf, IMAGE_FORMATS.get(ext, "PNG"))
    return buf.getvalue()


def _parse(data: bytes):
    return etree.fromstring(data, etree.XMLParser(
        resolve_entities=False, no_network=True, huge_tree=True))


def _ext(name: str) -> str:
    """Like splitext, but "_rels/.rels" has the extension .rels."""
    _, dot, ext = posixpath.basename(name).rpartition(".")
    return (dot + ext).lower()


def _local(tag) -> str:
    return etree.QName(tag).localname if isinstance(tag, str) else ""


def _paragraph_of(el):
    while el is not None:
        if el.tag in PARAGRAPHS:
            return el
        el = el.getparent()
    return None


def _groups(root):
    """Text to read as one string: [(node or None, text), ...] per paragraph.

    Word splits a name across runs freely, so each run cannot be searched
    alone. A None node is a tab or line break, kept so words do not fuse.
    """
    paragraphs, singles = {}, []
    for el in root.iter():
        name = _local(el.tag)
        if not name:
            # Comments and processing instructions carry nothing a reader sees.
            continue
        if name in RUN_TEXT or name in BREAKS:
            p = _paragraph_of(el)
            if p is not None:
                if name in RUN_TEXT:
                    paragraphs.setdefault(p, []).append((el, el.text or ""))
                else:
                    paragraphs.setdefault(p, []).append((None, BREAKS[name]))
                continue
        if el.text and el.text.strip():
            singles.append([(el, el.text)])
    return list(paragraphs.values()) + singles


def _scrub_group(group, m) -> None:
    text = "".join(t for _, t in group)
    hits = m.find(text)
    if not hits:
        return
    pos = 0
    for node, piece in group:
        start, end = pos, pos + len(piece)
        pos = end
        if node is None:
            continue
        out, at = [], start
        for h in hits:
            if h.end <= start or h.start >= end:
                continue
            out.append(text[at:max(at, h.start)])
            if h.start >= start:          # the first run of a match holds the token
                out.append(h.replacement)
            at = min(end, h.end)
        out.append(text[at:end])
        new = "".join(out)
        if new != piece:
            node.text = new
            # A token is text, so a numeric cell has to become a text cell.
            cell = node.getparent()
            if node.tag == f"{{{S}}}v" and cell is not None and cell.get("t") in (None, "n"):
                cell.set("t", "str")


def _is_visible(el, attr: str) -> bool:
    tag = _local(el.tag)
    return (attr in VISIBLE or (attr == "name" and tag in NAMED)
            or (attr == "name" and tag in ("author", "cmAuthor"))
            or (attr == "Target" and el.get("TargetMode") == "External"))


def _scrub_attributes(root, m) -> None:
    for el in root.iter(etree.Element):
        tag = _local(el.tag)
        for key, value in el.attrib.items():
            attr = _local(key)
            person = tag in ("person", "author", "cmAuthor")
            if attr in AUTHORS or attr == "userId" or (person and attr in ("displayName", "name")):
                # Comment authors may be nicknames no roster lists.
                hits = m.find(value)
                el.set(key, hits[0].replacement if hits else "Redacted")
            elif attr == "initials":
                el.set(key, "R")
            elif _is_visible(el, attr):
                el.set(key, m.scrub(value))
            elif len(value) >= 6:
                el.set(key, m.scrub(value, strong_only=True))


def _scrub_xml(name: str, data: bytes, m) -> bytes:
    root = _parse(data)
    if name == "docProps/core.xml":
        for el in root.iter(etree.Element):
            if _local(el.tag) in ("creator", "lastModifiedBy"):
                el.text = ""
    elif name == "docProps/app.xml":
        for el in root.iter(etree.Element):
            if _local(el.tag) in ("Company", "Manager"):
                el.text = ""
    for el in root.iter(f"{{{S}}}author"):
        # "tc=" entries are links to threaded comments, not names.
        if el.text and not el.text.startswith("tc="):
            hits = m.find(el.text)
            el.text = hits[0].replacement if hits else "Redacted"
    for group in _groups(root):
        _scrub_group(group, m)
    for el in root.iter(etree.Element):
        if el.tail and el.tail.strip():
            el.tail = m.scrub(el.tail)
    _scrub_attributes(root, m)
    return etree.tostring(root.getroottree(), xml_declaration=True,
                          encoding="UTF-8", standalone=True)


def _read(data: bytes) -> dict[str, bytes]:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if sum(i.file_size for i in z.infolist()) > MAX_UNPACKED:
                raise Hold("unpacks to more than 1 GB")
            return {i.filename: z.read(i) for i in z.infolist() if not i.is_dir()}
    except (zipfile.BadZipFile, RuntimeError):
        raise Hold("not a valid Office file, or password protected") from None


def scrub(data: bytes, m) -> bytes:
    parts = _read(data)
    if "[Content_Types].xml" not in parts:
        raise Hold("not a valid Office file")

    out: dict[str, bytes] = {}
    renamed: dict[str, str] = {}
    printers = set()
    for name, body in parts.items():
        ext = _ext(name)
        low = name.lower()
        if low.startswith("_xmlsignatures/"):
            raise Hold("digitally signed")
        if "/ink/" in low:
            raise Hold("contains handwriting")
        if m.scrub(name) != name:
            raise Hold("an internal part is named after a student")
        if ext in IMAGE_FORMATS or ext == ".svg":
            out[name] = blank_image(ext)
        elif ext in OTHER_IMAGES:
            renamed[name] = name + ".png"
            out[name + ".png"] = blank_image(".png")
        elif ext in EXTENSIONS:
            out[name] = scrub(body, m)
        elif "printersettings" in low:
            printers.add(posixpath.basename(name))      # can name a home printer
        elif ext in HARMLESS:
            out[name] = body
        elif ext in XML:
            out[name] = _scrub_xml(name, body, m)
        else:
            raise Hold(f"contains embedded content that cannot be checked ({ext or 'no type'})")

    _repair_links(out, renamed, printers)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        # Office expects the content types first. Fixed dates, so nothing leaks.
        for name in sorted(out, key=lambda n: n != "[Content_Types].xml"):
            info = zipfile.ZipInfo(name)
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, out[name])
    return buf.getvalue()


def _repair_links(out, renamed, printers) -> None:
    """Point relationships at renamed images, and drop removed parts."""
    if not renamed and not printers:
        return
    new_names = {posixpath.basename(o): posixpath.basename(n) for o, n in renamed.items()}
    for name in [n for n in out if n.endswith(".rels")]:
        root = _parse(out[name])
        dropped = set()
        for rel in list(root):
            if rel.get("TargetMode") == "External":
                continue
            folder, base = posixpath.split(rel.get("Target", ""))
            if base in new_names:
                rel.set("Target", posixpath.join(folder, new_names[base]))
            elif base in printers:
                dropped.add(rel.get("Id"))
                root.remove(rel)
        out[name] = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
        if dropped:
            owner = name.replace("_rels/", "").removesuffix(".rels")
            sheet = _parse(out[owner])
            for el in sheet.iter(etree.Element):
                for key, value in list(el.attrib.items()):
                    if _local(key) == "id" and key.startswith("{") and value in dropped:
                        del el.attrib[key]
            out[owner] = etree.tostring(sheet, xml_declaration=True,
                                        encoding="UTF-8", standalone=True)

    types = _parse(out["[Content_Types].xml"])
    ns = etree.QName(types).namespace
    for el in list(types):
        part = (el.get("PartName") or "").lstrip("/")
        if part in renamed or posixpath.basename(part) in printers:
            types.remove(el)
    if not any((el.get("Extension") or "").lower() == "png" for el in types):
        types.insert(0, etree.Element(f"{{{ns}}}Default", Extension="png",
                                      ContentType="image/png"))
    out["[Content_Types].xml"] = etree.tostring(
        types, xml_declaration=True, encoding="UTF-8", standalone=True)


def extract(data: bytes) -> tuple[list[str], list[str]]:
    """Everything readable in a scrubbed file: (text, structural attributes)."""
    text, structure = [], []
    for name, body in _read(data).items():
        ext = _ext(name)
        if ext in EXTENSIONS:
            t, s = extract(body)
            text += t
            structure += s
        elif ext in IMAGE_FORMATS or ext == ".svg":
            if body != blank_image(ext):
                raise Hold("an image was not removed")
        elif ext in XML:
            root = _parse(body)
            text += ["".join(t for _, t in g) for g in _groups(root)]
            for el in root.iter(etree.Element):
                if el.tail and el.tail.strip():
                    text.append(el.tail)
                for key, value in el.attrib.items():
                    (text if _is_visible(el, _local(key)) else structure).append(value)
    return text, [s for s in set(structure) if len(s) >= 6]
