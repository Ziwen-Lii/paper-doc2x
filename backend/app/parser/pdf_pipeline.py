from collections.abc import Iterator
from dataclasses import dataclass, field
import gc
from pathlib import Path
import re
from statistics import median
from uuid import uuid4

import pymupdf as fitz

from ..config import MAX_PAGES
from .layout import overlap_fraction, page_rect, reading_order, recurring_running_heads, running_head_key
from .math_guard import NativeText, display_markdown, display_regions, extract_text, protect_inline
from .merger import merge_continuation
from .table_figure import bind_captions, crop_asset, extract_structures, table_markdown


REFERENCES = re.compile(r"^(?:\d+(?:\.\d+)*\.?\s*)?(?:references|bibliography|works cited)\s*[.:]?\s*$", re.I)
APPENDIX = re.compile(r"^(?:\d+(?:\.\d+)*\.?\s*)?appendi(?:x|ces)\b", re.I)
APPENDIX_LABEL = re.compile(r"^([A-Z](?:\.\d+)*)\.?\s+[A-Z][\w-]*(?:\s+\S+)*$")
CAPTION = re.compile(r"^(?:fig(?:ure)?\.?|table)\s+[A-Z]?\d+[a-z]?\s*[.:–—-]", re.I)
NUMBERED_HEADING = re.compile(r"^(\d+(?:\.\d+)*)\.?\s+[A-Z]")
NAMED_HEADINGS = {
    "abstract", "introduction", "background", "related work", "method", "methods",
    "methodology", "materials and methods", "results", "experiments", "evaluation",
    "discussion", "limitations", "conclusion", "conclusions", "acknowledgments",
    "acknowledgements", "supplementary material",
}
NON_PROSE = {"display_math", "figure", "reference", "header_footer"}


@dataclass
class SectionState:
    headings: list[tuple[int, str]] = field(default_factory=list)
    in_references: bool = False
    title_found: bool = False

    @property
    def path(self):
        return " / ".join(text for _, text in self.headings)

    def add_heading(self, text):
        numbered = NUMBERED_HEADING.match(text) or APPENDIX_LABEL.match(text)
        level = numbered[1].count(".") + 1 if numbered else 1
        self.headings = [item for item in self.headings if item[0] < level]
        self.headings.append((level, text))


def _block(page_no, box, kind, text="", markdown="", **fields):
    return {
        "id": uuid4().hex,
        "page_no": page_no,
        "order_idx": 0,
        "col_idx": 0,
        "bbox": list(box),
        "block_type": kind,
        "section_path": "",
        "source_text": text,
        "source_md": markdown,
        "placeholders": {},
        "asset_path": None,
        "merge_group_id": None,
        "merge_part": 0,
        "status": "skipped" if kind in NON_PROSE else "pending",
        "table": None,
        "caption_of": None,
        **fields,
    }


def _text_kind(text, block, size, body_size, height, page_no, width):
    lines = block["lines"]
    spans = [s for line in lines for s in line["spans"] if len(s["text"].strip()) >= 3]
    short = len(text.split()) <= 15 and len(lines) <= 2 and not re.search(r"[.?!;]$", text)
    heading_name = text.casefold().strip(":")
    if CAPTION.match(text):
        return "caption"
    if REFERENCES.match(text) or APPENDIX.match(text) or heading_name == "abstract" or (
        heading_name in NAMED_HEADINGS and size >= body_size * 0.93
    ):
        return "heading"

    x0, y0, x1, _ = block["bbox"]
    if (page_no == 1 and y0 < height * 0.29 and size >= body_size * 1.30
            and len(text.split()) >= 3 and (x1 - x0 >= width * 0.43 or size >= body_size * 1.55)):
        return "title"
    styled_chars = sum(len(s["text"]) for s in spans if s["flags"] & fitz.TEXT_FONT_BOLD)
    bold = styled_chars >= len(text) * 0.65
    if short and NUMBERED_HEADING.match(text):
        return "heading"
    appendix = APPENDIX_LABEL.match(text)
    if short and appendix and ("." in appendix[1] or bold or size >= body_size * 1.14):
        return "heading"
    has_words = bool(re.search(r"[A-Za-z]{2,}(?:\s+[A-Za-z]{2,})+", text))
    descriptive = (
        short and has_words and ":" not in text.rstrip(":")
        and all(abs(line["dir"][1]) <= 0.1 for line in lines)
    )
    if descriptive and (size > body_size * 1.14 or bold and size >= body_size * 0.94):
        return "heading"
    if y0 > height * 0.80 and size < body_size * 0.91:
        return "footnote"
    return "paragraph"


def _max_size(block):
    return max(span["size"] for line in block["lines"] for span in line["spans"])


def _join_title_lines(raw, body_size, bounds):
    items = sorted(raw, key=lambda b: (b["bbox"][1], b["bbox"][0]))
    for index, first in enumerate(items[:-1]):
        text, _, _ = extract_text(first["lines"])
        size = _max_size(first)
        if _text_kind(text, first, size, body_size, bounds.height, 1, bounds.width) != "title":
            continue
        first_box = fitz.Rect(first["bbox"])
        merged = []
        for following in items[index + 1:]:
            box = fitz.Rect(following["bbox"])
            related = (
                len(following["lines"]) == 1
                and not any(abs(line["dir"][1]) > 0.1 for line in following["lines"])
                and abs(_max_size(following) - size) < 0.5
                and 0 <= box.y0 - first_box.y1 <= size * 0.6
                and (
                    abs(box.x0 - first_box.x0) < size * 0.6
                    or abs((box.x0 + box.x1) - (first_box.x0 + first_box.x1)) < size * 1.5
                )
            )
            if not related:
                break
            first["lines"].extend(following["lines"])
            first_box |= box
            first["bbox"] = tuple(first_box)
            merged.append(following["number"])
        return [item for item in raw if item["number"] not in merged]
    return raw


def _is_margin_stamp(text, item, bounds):
    x0, _, x1, _ = item["bbox"]
    return (
        text.startswith("arXiv:")
        and (x1 < bounds.width * 0.10 or x0 > bounds.width * 0.90)
        and all(abs(line["dir"][1]) > 0.9 for line in item["lines"])
    )


def _expand_figure_boxes(raw, figures, bounds):
    body_fonts = {
        span["font"]
        for item in raw for line in item["lines"] for span in line["spans"]
        if len(span["text"]) >= 48 and len(span["text"].split()) >= 6
    }
    expanded = [fitz.Rect(figure) for figure in figures]
    for item in raw:
        text, _, _ = extract_text(item["lines"])
        if not text or len(text.split()) > 8 or CAPTION.match(text) or ":" in text:
            continue
        box = fitz.Rect(item["bbox"])
        fonts = {span["font"] for line in item["lines"] for span in line["spans"]}
        rotated = all(abs(line["dir"][1]) > 0.9 for line in item["lines"])
        numeric = bool(re.fullmatch(r"[\d. ,%+−–-]+", text))
        chart_font = bool(body_fonts and fonts.isdisjoint(body_fonts))
        if not (rotated or numeric or chart_font):
            continue
        candidates = []
        for index, figure in enumerate(figures):
            x_gap = max(0, box.x0 - figure.x1, figure.x0 - box.x1)
            y_gap = max(0, box.y0 - figure.y1, figure.y0 - box.y1)
            if (x_gap == 0 and y_gap <= 19) or (y_gap == 0 and x_gap <= 30):
                candidates.append((x_gap + y_gap, index))
        if candidates:
            _, index = min(candidates)
            expanded[index] = (expanded[index] | box) & bounds
    return expanded


def _text_blocks(page, raw, running_heads, structures, assets_dir):
    rect = page_rect(page)
    page_no = page.number + 1
    sizes = [
        span["size"] for b in raw for line in b["lines"]
        for span in line["spans"] if len(span["text"].strip()) >= 6
    ]
    long_spans = [
        span["size"] for b in raw for line in b["lines"] for span in line["spans"]
        if len(span["text"].strip()) >= 24 and len(span["text"].split()) >= 4
    ]
    body_size = median(long_spans or sizes or [10.0])
    if page_no == 1:
        raw = _join_title_lines(raw, body_size, rect)
    blocks = []
    native = []
    for item in raw:
        text, fragments, math_chars = extract_text(item["lines"])
        if not text:
            continue
        box = fitz.Rect(item["bbox"])
        if running_head_key(text, box, rect.height) in running_heads or _is_margin_stamp(text, item, rect):
            blocks.append(_block(page_no, box, "header_footer", text, text))
            continue
        if any(overlap_fraction(box, structure) > 0.80 for structure in structures):
            continue
        native.append(NativeText(item, box, text, fragments, math_chars))

    occupied = set()
    for index, (box, group, text) in enumerate(display_regions(native, rect, body_size)):
        occupied.update(piece.item["number"] for piece in group)
        path = crop_asset(page, box, assets_dir, f"math_p{page_no}_{index}.png", 200)
        # Native extraction cannot recover the semantic TeX of scattered glyphs.
        markdown = display_markdown(text) if len(group) == 1 and not group[0].fragments else ""
        blocks.append(_block(page_no, box, "display_math", text, markdown, asset_path=path))

    for piece in native:
        item, box, text = piece.item, piece.box, piece.text
        if item["number"] in occupied:
            continue
        size = _max_size(item)
        kind = _text_kind(text, item, size, body_size, rect.height, page_no, rect.width)
        markdown, placeholders = protect_inline(text, piece.fragments)
        blocks.append(_block(page_no, box, kind, text, markdown, placeholders=placeholders))
    return blocks


def _parse_page(page, running_heads, assets_dir, state, mode):
    rect = page_rect(page)
    page_no = page.number + 1
    tables, figures = extract_structures(page)
    raw = [b for b in page.get_text("dict", flags=fitz.TEXTFLAGS_TEXT)["blocks"] if b["type"] == 0]
    figures = _expand_figure_boxes(raw, figures, rect)
    blocks = _text_blocks(page, raw, running_heads, [box for box, _ in tables] + figures, assets_dir)
    native_chars = sum(
        len("".join(span["text"].split()))
        for block in raw for line in block["lines"] for span in line["spans"]
    ) if mode == "hybrid_ocr" else 20
    if native_chars < 20:
        from .ocr_optional import recognize_page

        if lines := recognize_page(page):
            # The original remains available in the PDF viewer. A raster scan
            # covering the entire page would duplicate the OCR content.
            figures = [box for box in figures if overlap_fraction(rect, box) < 0.80]
            blocks = []
            for line in lines:
                text = line.text
                kind = "heading" if REFERENCES.match(text) or APPENDIX.match(text) else "paragraph"
                markdown, placeholders = protect_inline(text, [])
                blocks.append(_block(page_no, line.bbox, kind, text, markdown, placeholders=placeholders))
    for index, (box, rows) in enumerate(tables):
        path = crop_asset(page, box, assets_dir, f"table_p{page_no}_{index}.png", 180)
        markdown = table_markdown(rows)
        blocks.append(_block(page_no, box, "table", markdown, markdown, table=rows, asset_path=path))
    for index, box in enumerate(figures):
        path = crop_asset(page, box, assets_dir, f"fig_p{page_no}_{index}.png", 180)
        blocks.append(_block(page_no, box, "figure", asset_path=path))

    blocks = reading_order(blocks, rect.width, rect.height)
    bind_captions(blocks)
    previous = None
    for index, block in enumerate(blocks):
        block["order_idx"] = index
        kind = block["block_type"]
        if kind == "header_footer":
            continue
        text = block["source_text"]
        if kind == "heading":
            appendix = APPENDIX.match(text) or (
                APPENDIX_LABEL.match(text) and not text.endswith((".", "?", "!", ";"))
            )
            if appendix:
                state.in_references = False
            if REFERENCES.match(text):
                state.in_references = True
            if not state.in_references or REFERENCES.match(text):
                state.add_heading(text)
        if kind == "title":
            if state.title_found:
                block["block_type"] = "heading"
                state.add_heading(text)
            state.title_found = True
        if state.in_references:
            if kind in {"heading", "paragraph", "footnote", "caption"}:
                block["block_type"] = "reference"
            block["status"] = "skipped"
        block["section_path"] = state.path
        merge_continuation(previous, block)
        previous = block

    return {
        "page_no": page_no, "width": rect.width, "height": rect.height,
        "rotation": page.rotation, "blocks": blocks,
    }


def _boundary(blocks, direction):
    if direction == "last":
        blocks = reversed(blocks)
    return next((b for b in blocks if b["block_type"] != "header_footer"), None)


def parse_pdf(pdf_path: Path, assets_dir: Path, mode: str = "fast_native") -> Iterator[dict]:
    """Yield page IR incrementally with one page of lookahead for boundary sentences."""
    if mode not in {"fast_native", "hybrid_ocr", "vision_vlm"}:
        raise ValueError("Unknown PDF parse mode")
    assets_dir.mkdir(parents=True, exist_ok=True)
    with fitz.open(pdf_path) as doc:
        if doc.needs_pass:
            raise ValueError("Password-protected PDFs are not supported")
        if doc.page_count > MAX_PAGES:
            raise ValueError(f"Maximum supported length is {MAX_PAGES} pages")
        if doc.page_count < 1:
            raise ValueError("The PDF contains no pages")

        running_heads = recurring_running_heads(doc)
        state = SectionState()
        previous = None
        for page in doc:
            current = _parse_page(page, running_heads, assets_dir, state, mode)
            if previous is not None:
                merge_continuation(
                    _boundary(previous["blocks"], "last"), _boundary(current["blocks"], "first")
                )
                yield previous
                if previous["page_no"] % 10 == 0:
                    gc.collect()
            previous = current
        if previous is not None:
            yield previous
