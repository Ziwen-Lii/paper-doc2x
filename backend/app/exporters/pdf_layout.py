from collections import defaultdict
from html import escape
import json
import os
from pathlib import Path
import re
from statistics import median
import xml.etree.ElementTree as ET

from latex2mathml.converter import convert
import pymupdf as fitz

from .common import ExportSource, translated


REPLACEABLE = {"title", "heading", "paragraph", "caption", "footnote", "reference"}
OVERFLOW_TITLE = "译文超出版面"
FONT_PATHS = (
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    "/Library/Fonts/Arial Unicode.ttf",
    "/Library/Fonts/NotoSerifSC-Regular.otf",
    "/System/Library/Fonts/STHeiti Light.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STSongti.ttf",
    "/System/Library/Fonts/Supplemental/Songti.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
)
INLINE = re.compile(r"(?<![\\$])\$([^$\n]+)\$(?!\$)|\*\*([^*\n]+)\*\*|`([^`\n]+)`")
SUPERSCRIPT = str.maketrans("0123456789+-=()", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾")
SUBSCRIPT = str.maketrans("0123456789+-=()", "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎")


def _font_resources():
    configured = os.environ.get("PAPER_DOC2X_CJK_FONT")
    paths = [Path(configured).expanduser()] if configured else []
    for path in paths + [Path(name) for name in FONT_PATHS]:
        if not path.is_file():
            continue
        archive = fitz.Archive(str(path.parent))
        filename = json.dumps(path.name, ensure_ascii=False)
        css = "@font-face { font-family: PaperCJK; src: url(" + filename + "); }"
        try:
            with fitz.open() as trial:
                page = trial.new_page(width=180, height=80)
                page.insert_htmlbox(
                    page.rect, "<b>简体中文</b> 试译 x² α。",
                    css=css + "body { font-family: PaperCJK, sans-serif; }",
                    archive=archive,
                )
                trial.subset_fonts()
                compact = len(trial.tobytes(garbage=4, deflate=True, deflate_fonts=True)) < 384 * 1024
                if compact and "简体中文" in page.get_text():
                    return css, archive
        except (ValueError, RuntimeError):
            continue
    return "", None


def _math_node(node):
    tag = node.tag.rsplit("}", 1)[-1]
    parts = [_math_node(child) for child in node]
    if tag in {"mi", "mn", "mo", "mtext"}:
        return escape(node.text or "")
    if tag in {"msub", "msup", "msubsup"} and parts:
        scripts = ("sub", "sup") if tag == "msubsup" else (tag[1:],)
        result = parts[0]
        for name, value in zip(scripts, parts[1:]):
            if re.fullmatch(r"[\d+\-=()]+", value):
                codepoints = SUPERSCRIPT if name == "sup" else SUBSCRIPT
                result += value.translate(codepoints)
            else:
                result += f"<{name}>{value}</{name}>"
        return result
    if tag == "mfrac" and len(parts) == 2:
        return f"({parts[0]})/({parts[1]})"
    if tag == "msqrt":
        return "√(" + "".join(parts) + ")"
    if tag == "mroot" and len(parts) == 2:
        return f"<sup>{parts[1]}</sup>√({parts[0]})"
    if tag in {"mover", "munder", "munderover", "mtable", "mtr"}:
        raise ValueError("Complex inline formula")
    return "".join(parts) or escape(node.text or "")


def _inline_html(text):
    pieces = []
    position = 0
    for match in INLINE.finditer(text):
        pieces.append(escape(text[position:match.start()]))
        if match[1] is not None:
            try:
                formula = _math_node(ET.fromstring(convert(match[1])))
            except Exception:
                formula = ""
            pieces.append(f'<span class="math">{formula or escape(match[1])}</span>')
        elif match[2] is not None:
            pieces.append(f"<strong>{escape(match[2])}</strong>")
        else:
            pieces.append(f"<code>{escape(match[3])}</code>")
        position = match.end()
    pieces.append(escape(text[position:]))
    return "".join(pieces).replace("\n", "<br>")


def _block_bbox(block, bounds):
    try:
        box = fitz.Rect(block["bbox"]) & bounds
    except (KeyError, TypeError, ValueError):
        return fitz.Rect()
    return box if box.is_valid and not box.is_infinite else fitz.Rect()


def _size_for(box, spans, kind):
    sizes = []
    for span in spans:
        area = fitz.Rect(span["bbox"])
        if area.get_area() and (area & box).get_area() >= area.get_area() * 0.70:
            sizes.append(span["size"])
    defaults = {"title": 16, "heading": 11.5, "caption": 9, "footnote": 8}
    size = median(sizes) if sizes else defaults.get(kind, 10)
    return min(size, box.height * 0.90)


def _spare_space(box, others, bounds):
    y = min(bounds.y1 - max(10, bounds.height * 0.035), box.y1 + min(32, box.height))
    for other in others:
        x_overlap = min(other.x1, box.x1) - max(other.x0, box.x0)
        if x_overlap <= 1 or other.y1 <= box.y0 or other == box:
            continue
        if other.y0 <= box.y1:
            return box
        y = min(y, other.y0 - 2)
    return fitz.Rect(box.x0, box.y0, box.x1, max(box.y1, y))


def _block_css(font_css, size, kind, centered):
    family = "PaperCJK, sans-serif" if font_css else "sans-serif"
    weight = "bold" if kind in {"title", "heading"} else "normal"
    align = "center" if centered else "left"
    return (
        font_css + f"body {{ margin:0; font-family:{family}; font-size:{size:.2f}pt; "
        f"font-weight:{weight}; color:#151515; line-height:1.08; text-align:{align}; }}"
        ".math { font-family: serif; font-weight: normal; }"
        "code { font-family: monospace; }"
    )


def _place_overlay(page, page_blocks, font_css, archive, *, scanned=False):
    bounds = page.rect
    entries = [(block, _block_bbox(block, bounds)) for block in page_blocks]
    spans = [
        span for block in page.get_text("dict", flags=fitz.TEXTFLAGS_TEXT)["blocks"]
        if block["type"] == 0 for line in block["lines"] for span in line["spans"]
        if span["text"].strip()
    ]
    redactions = []
    notes = []
    with fitz.open() as overlay:
        layer = overlay.new_page(width=bounds.width, height=bounds.height)
        for block, box in entries:
            kind = block["block_type"]
            if (box.is_empty or kind not in REPLACEABLE or block.get("status") == "skipped"
                    or not block.get("translated_md", "").strip()):
                continue
            text = translated(block)
            if not text:
                continue
            markup = _inline_html(text)
            size = _size_for(box, spans, kind)
            centered = kind == "title" and abs((box.x0 + box.x1 - bounds.width) / 2) < 14
            css = _block_css(font_css, size, kind, centered)
            if font_css:
                # When an unusual glyph cannot be embedded by a system font, use
                # MuPDF's built-in fallback for this box.
                fallback = _block_css("", size, kind, centered)
            else:
                fallback = css
            expanded = _spare_space(box, [area for _, area in entries if not area.is_empty], bounds)
            unplaced = True
            attempts = [(box, 0.68)]
            if expanded != box:
                attempts.append((expanded, 0.68))
            attempts.append((expanded, 0.50))
            for target, scale in attempts:
                try:
                    spare, _ = layer.insert_htmlbox(target, markup, css=css, archive=archive, scale_low=scale)
                except (ValueError, RuntimeError):
                    spare, _ = layer.insert_htmlbox(target, markup, css=fallback, scale_low=scale)
                if spare >= 0:
                    redactions.append(box)
                    unplaced = False
                    break
            if unplaced:
                notes.append((box.tl, text))
        if redactions:
            # Font buffers created by insert_htmlbox are large until subsetted.
            # Compile one page at a time before grafting into the output document.
            overlay.subset_fonts()
            data = overlay.tobytes(garbage=4, deflate=True, deflate_fonts=True)
            for box in redactions:
                page.add_redact_annot(box, fill=(1, 1, 1) if scanned else False, cross_out=False)
            page.apply_redactions(
                images=fitz.PDF_REDACT_IMAGE_NONE, graphics=fitz.PDF_REDACT_LINE_ART_NONE,
                text=fitz.PDF_REDACT_TEXT_REMOVE,
            )
            with fitz.open(stream=data, filetype="pdf") as compiled:
                page.show_pdf_page(bounds, compiled, 0)
    for point, text in notes:
        note = page.add_text_annot(point, text)
        note.set_info(title=OVERFLOW_TITLE)
        note.update()


def layout_document(source: ExportSource):
    """Return a translated copy with original page dimensions, rotation and vectors."""
    document = fitz.open(source.source_pdf)
    by_page = defaultdict(list)
    for block in source.blocks:
        by_page[block["page_no"]].append(block)
    try:
        font_css, archive = _font_resources()
        for page in document:
            blocks = by_page.get(page.number + 1)
            if not blocks or not any(b.get("translated_md") for b in blocks):
                continue
            rotation = page.rotation
            if rotation:
                page.set_rotation(0)
            try:
                scanned = (
                    source.document.get('parse_mode') == 'hybrid_ocr'
                    and len(page.get_text().strip()) < 20
                )
                _place_overlay(page, blocks, font_css, archive, scanned=scanned)
            finally:
                if rotation:
                    page.set_rotation(rotation)
        return document
    except BaseException:
        document.close()
        raise


def save_pdf(document, destination):
    document.save(destination, garbage=4, deflate=True, deflate_fonts=True)


def export_layout(source: ExportSource, destination: Path) -> None:
    with layout_document(source) as document:
        save_pdf(document, destination)
