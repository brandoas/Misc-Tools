"""Scrub PDF files. Text is deleted from the page, not covered with a box."""

from __future__ import annotations

from collections import Counter

import pymupdf as fitz

from .errors import Hold
from .office import blank_image

fitz.TOOLS.mupdf_display_errors(False)

#: Anything larger than the placeholder is an image that was not removed.
PLACEHOLDER = 64


def _open(data: bytes):
    try:
        doc = fitz.open(stream=data, filetype="pdf")
    except Exception:
        raise Hold("not a readable PDF") from None
    if doc.needs_pass:
        raise Hold("password protected")
    return doc


def _chars(page) -> list[dict | None]:
    """Characters in reading order, with None where a line or block ends."""
    out = []
    for block in page.get_text("rawdict", flags=fitz.TEXT_PRESERVE_WHITESPACE)["blocks"]:
        for line in block.get("lines", []):
            for span in line["spans"]:
                out += [{**c, "size": span["size"], "line": id(line), "dir": line["dir"]} for c in span["chars"]]
            out.append(None)
    return out


def _letters(text: str) -> Counter:
    return Counter(c for c in text if not c.isspace())


def _remove_images(doc) -> None:
    blank = blank_image(".png")
    done = set()
    for page in doc:
        for img in page.get_images(full=True):
            if img[0] not in done:
                page.replace_image(img[0], stream=blank)
                done.add(img[0])
        # Inline images have no object to replace, so they are redacted.
        inline = [i for i in page.get_image_info(xrefs=True) if not i["xref"]]
        for i in inline:
            page.add_redact_annot(fitz.Rect(i["bbox"]), fill=False)
        if inline:
            page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_REMOVE,
                                  graphics=fitz.PDF_REDACT_LINE_ART_NONE,
                                  text=fitz.PDF_REDACT_TEXT_NONE)


def _scrub_page(page, m) -> None:
    chars = _chars(page)
    text = "".join(c["c"] if c else "\n" for c in chars)
    if text.count("�") > 10:
        raise Hold("uses a font whose text cannot be read")
    if len(text.strip()) < 5 and len(page.get_drawings()) > 100:
        raise Hold("the text is drawn as shapes and cannot be read")

    labels = []
    for hit in m.find(text):
        lines: dict = {}
        for c in chars[hit.start:hit.end]:
            if c:
                lines.setdefault(c["line"], []).append(c)
        for n, run in enumerate(lines.values()):
            box = fitz.Rect(run[0]["bbox"])
            for c in run[1:]:
                box |= fitz.Rect(c["bbox"])
            # Only the middle of the line, or the lines above and below go too.
            dx, dy = run[0]["dir"]
            sideways = abs(dy) > abs(dx)
            along, across = (box.height, box.width) if sideways else (box.width, box.height)
            inset, quarter = min(0.3, along / 10), across / 4
            trim = (quarter, inset) if sideways else (inset, quarter)
            page.add_redact_annot(
                fitz.Rect(box.x0 + trim[0], box.y0 + trim[1],
                          box.x1 - trim[0], box.y1 - trim[1]), fill=False)
            if n == 0:
                turn = (90 if dy < 0 else 270) if sideways else (0 if dx > 0 else 180)
                labels.append((run[0]["origin"], hit.replacement, along, run[0]["size"], turn))
    if not labels:
        return
    page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE,
                          graphics=fitz.PDF_REDACT_LINE_ART_NONE)
    # The page must have lost the matched characters and nothing else. A box in
    # the wrong place would leave pieces of a name that no search recognizes.
    expected = _letters(text)
    for hit in m.find(text):
        expected -= _letters(text[hit.start:hit.end])
    if _letters("".join(c["c"] for c in _chars(page) if c)) != expected:
        raise Hold("text could not be removed cleanly")
    for origin, label, width, size, turn in labels:
        natural = fitz.get_text_length(label, fontsize=size)
        fit = max(4, min(size, size * width / natural))
        page.insert_text(fitz.Point(origin), label, fontsize=fit, rotate=turn)


def scrub(data: bytes, m) -> bytes:
    doc = _open(data)
    if doc.embfile_count():
        raise Hold("has files attached inside the PDF")
    doc.bake()              # comments and form answers become ordinary page text
    _remove_images(doc)
    # A pass of its own, because a page object keeps its old coordinates.
    for page in doc:
        if page.rotation:
            page.remove_rotation()
    for page in doc:
        _scrub_page(page, m)
        for link in page.get_links():
            uri = link.get("uri") or link.get("file") or ""
            if m.scrub(uri) != uri:
                page.delete_link(link)

    toc = doc.get_toc()
    if toc:
        doc.set_toc([[level, m.scrub(title), page] for level, title, page in toc])
    # The accessibility tree repeats alt text, which often holds file paths.
    root = doc.pdf_catalog()
    for key in ("StructTreeRoot", "MarkInfo", "PieceInfo"):
        doc.xref_set_key(root, key, "null")
    for page in doc:
        doc.xref_set_key(page.xref, "PieceInfo", "null")
    doc.scrub(metadata=True, xml_metadata=True, javascript=True, attached_files=True,
              embedded_files=True, hidden_text=True, thumbnails=True,
              redactions=False, remove_links=False, reset_fields=False,
              reset_responses=False, clean_pages=True)
    return doc.tobytes(garbage=4, deflate=True, clean=True)


def extract(data: bytes) -> tuple[list[str], list[str]]:
    doc = _open(data)
    text, structure = [], []
    for page in doc:
        text.append(page.get_text("text"))
        text += [link.get("uri") or link.get("file") or "" for link in page.get_links()]
        for i in page.get_image_info():
            if i["width"] > PLACEHOLDER or i["height"] > PLACEHOLDER:
                raise Hold("an image was not removed")
    text += [title for _, title, _ in doc.get_toc()]
    text += [str(v) for k, v in doc.metadata.items() if v and k not in ("format", "encryption")]
    for xref in range(1, doc.xref_length()):
        if doc.xref_get_key(xref, "Subtype")[1] == "/Image":
            for side in ("Width", "Height"):
                if int(doc.xref_get_key(xref, side)[1] or 0) > PLACEHOLDER:
                    raise Hold("an image was not removed")
        structure.append(doc.xref_object(xref, compressed=True))
    return text, structure
