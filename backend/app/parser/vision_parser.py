"""Page-level vision parsing using Codex (e.g. gpt-6-luna) / Vision LLM providers."""

import asyncio
from math import sqrt
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from uuid import uuid4

import pymupdf as fitz

from ..providers.base import Provider, extract_json
from .layout import overlap_fraction
from .math_guard import protect_inline
from .merger import merge_continuation
from .pdf_pipeline import APPENDIX, APPENDIX_LABEL, POST_REFERENCE_HEADING, REFERENCES, SectionState
from .table_figure import bind_captions

ALLOWED_TYPES = {
    "title", "heading", "paragraph", "display_math",
    "table", "caption", "footnote", "reference",
}
NON_PROSE = {"display_math", "figure", "reference", "header_footer"}
MARKDOWN_TABLE_SEP = re.compile(r"^\|?\s*:?-{2,}:?(?:\s*\|\s*:?-{2,}:?)*\s*\|?$")
MARKDOWN_NOISE = re.compile(r"(?:^#{1,6}\s+|\*\*|__|[*_`]|\\\[|\\\]|\$\$|\$|\\(?:mathrm|mathbf|mathcal|mathbb|text|operatorname)\{|\{|\})")
FENCE_RE = re.compile(r"^```[a-zA-Z]*\s*\n?([\s\S]*?)\n?```$")
MAX_VISION_PIXELS = 4_500_000


def render_page_png(pdf_path: Path, page_no: int, destination: Path, dpi: int = 160) -> tuple[float, float]:
    with fitz.open(pdf_path) as doc:
        page = doc[page_no - 1]
        rect = page.rect * page.derotation_matrix
        area = max(1.0, page.rect.get_area())
        capped_dpi = min(dpi, max(72, int(72 * sqrt(MAX_VISION_PIXELS / area))))
        pix = page.get_pixmap(dpi=capped_dpi, annots=False)
        pix.save(destination)
        return rect.width, rect.height


def _split_table_row(line: str) -> list[str]:
    """Split a Markdown table row without breaking on escaped pipes or inline math |x|."""
    text = line.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|") and not text.endswith(r"\|"):
        text = text[:-1]
    cells: list[str] = []
    buf: list[str] = []
    in_math = False
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text):
            if text[i + 1] == "|" and not in_math:
                buf.append("|")
            else:
                buf.append(text[i:i + 2])
            i += 2
            continue
        if ch == "$":
            in_math = not in_math
            buf.append(ch)
            i += 1
            continue
        if ch == "|" and not in_math:
            cells.append("".join(buf).strip())
            buf.clear()
            i += 1
            continue
        buf.append(ch)
        i += 1
    cells.append("".join(buf).strip())
    return cells


def _parse_markdown_table(markdown: str) -> list[list[str]] | None:
    lines = [line.strip() for line in markdown.splitlines() if line.strip() and "|" in line]
    if len(lines) < 2:
        return None
    rows = []
    for line in lines:
        if MARKDOWN_TABLE_SEP.match(line):
            continue
        cells = _split_table_row(line)
        if cells:
            rows.append(cells)
    if len(rows) < 2:
        return None
    width = max(len(r) for r in rows)
    return [r + [""] * (width - len(r)) for r in rows]


def _plain_fingerprint(text: str) -> str:
    cleaned = MARKDOWN_NOISE.sub("", text)
    return " ".join(cleaned.casefold().split())


def _match_native_block(kind: str, text: str, native_blocks: list[dict], used: set[int]) -> dict | None:
    needle = _plain_fingerprint(text)[:64]
    if needle and len(needle) >= 6:
        prefix = needle[:24]
        for idx, nb in enumerate(native_blocks):
            if idx in used or nb["block_type"] in {"header_footer", "figure"}:
                continue
            hay = _plain_fingerprint(nb.get("source_text") or "")
            if not hay:
                continue
            if prefix in hay or (len(hay) >= 12 and hay[:16] in needle):
                used.add(idx)
                return nb
    # Fallback by same block type order when text differs (e.g. display_math/table).
    for idx, nb in enumerate(native_blocks):
        if idx in used:
            continue
        if nb["block_type"] == kind:
            used.add(idx)
            return nb
    return None


def _normalize_display_math(markdown: str) -> str:
    stripped = markdown.strip()
    if m := FENCE_RE.match(stripped):
        stripped = m.group(1).strip()
    # Handle trailing equation numbers outside $$...$$ such as "$$x+y=z$$ (1)"
    eq_num = None
    trailing = re.match(r"^\$\$([\s\S]+?)\$\$\s*\(([^()]{1,16})\)\s*$", stripped)
    if trailing:
        stripped = trailing.group(1).strip()
        eq_num = trailing.group(2).strip()
    elif stripped.startswith("$$") and stripped.endswith("$$") and len(stripped) > 4:
        stripped = stripped[2:-2].strip()
    elif stripped.startswith(r"\[") and stripped.endswith(r"\]") and len(stripped) > 4:
        stripped = stripped[2:-2].strip()
    else:
        stripped = stripped.strip("$").strip()
    if eq_num and r"\tag{" not in stripped:
        stripped = f"{stripped} \\tag{{{eq_num}}}"
    if "\n" in stripped:
        return f"$$\n{stripped}\n$$"
    return f"$${stripped}$$"


def is_reference_only_page(native_page: dict) -> bool:
    """Skip pure bibliography pages while retaining mixed appendix pages."""
    content = [b for b in native_page.get("blocks", []) if b["block_type"] != "header_footer"]
    return bool(content) and all(
        block["block_type"] == "reference"
        or (
            block["block_type"] == "heading"
            and REFERENCES.fullmatch((block.get("source_text") or "").strip())
        )
        or (
            block["block_type"] in {"figure", "table", "display_math"}
            and block.get("status") == "skipped"
            and REFERENCES.fullmatch((block.get("section_path") or "").rsplit(" / ", 1)[-1])
        )
        for block in content
    )


def _build_vision_blocks(
    raw_blocks: list[dict],
    page_no: int,
    width: float,
    height: float,
    native_blocks: list[dict],
    section_path: str = "",
    state: SectionState | None = None,
) -> list[dict]:
    page_bounds = fitz.Rect(0, 0, width, height)
    figures = [
        b for b in native_blocks
        if b["block_type"] == "figure"
        and overlap_fraction(page_bounds, fitz.Rect(b["bbox"])) < 0.80
    ]
    top_headers = [b for b in native_blocks if b["block_type"] == "header_footer" and b["bbox"][3] <= height * 0.5]
    bottom_footers = [b for b in native_blocks if b["block_type"] == "header_footer" and b["bbox"][3] > height * 0.5]
    used_native: set[int] = set()
    margin_x = max(36.0, width * 0.08)
    margin_y = max(42.0, height * 0.06)
    usable_h = max(100.0, height - 2 * margin_y)
    step = usable_h / max(1, len(raw_blocks))

    sec_state = state if state is not None else SectionState()
    if state is None:
        sec_state.seed_path(section_path)

    parsed_blocks: list[dict] = []
    for idx, entry in enumerate(raw_blocks):
        if not isinstance(entry, dict):
            continue
        kind = str(entry.get("type") or "paragraph").strip()
        if kind not in ALLOWED_TYPES:
            kind = "paragraph"
        markdown = str(entry.get("markdown") or "").strip()
        if not markdown:
            continue

        matched_native = _match_native_block(kind, markdown, native_blocks, used_native)
        if matched_native is not None:
            matched_box = matched_native["bbox"]
            col_idx = matched_native.get("col_idx", 0)
        else:
            y0 = round(margin_y + idx * step, 2)
            y1 = round(min(height - margin_y, y0 + max(18.0, step * 0.85)), 2)
            matched_box = [round(margin_x, 2), y0, round(width - margin_x, 2), y1]
            col_idx = 0

        table_rows = None
        placeholders = {}
        asset_path = None
        source_text = markdown
        source_md = markdown

        if kind == "display_math":
            source_md = _normalize_display_math(markdown)
            source_text = source_md
            if matched_native and matched_native.get("block_type") == "display_math":
                asset_path = matched_native.get("asset_path")
        elif kind == "table":
            table_rows = _parse_markdown_table(markdown)
            if matched_native and matched_native.get("block_type") == "table":
                asset_path = matched_native.get("asset_path")
        elif kind == "heading":
            clean_heading = re.sub(r"^#{1,6}\s+", "", markdown).strip()
            source_text = clean_heading
            source_md, placeholders = protect_inline(clean_heading, [])
            if APPENDIX.match(clean_heading) or POST_REFERENCE_HEADING.match(clean_heading) or (
                APPENDIX_LABEL.match(clean_heading) and not clean_heading.endswith((".", "?", "!", ";"))
            ):
                sec_state.in_references = False
            if REFERENCES.match(clean_heading):
                sec_state.in_references = True
            if not sec_state.in_references or REFERENCES.match(clean_heading):
                sec_state.add_heading(clean_heading)
        elif kind == "title":
            clean_title = re.sub(r"^#{1,6}\s+", "", markdown).strip()
            source_text = clean_title
            source_md, placeholders = protect_inline(clean_title, [])
            sec_state.title_found = True
        elif kind not in NON_PROSE:
            source_md, placeholders = protect_inline(markdown, [])

        reference_content = sec_state.in_references and not REFERENCES.fullmatch(source_text)
        if reference_content and kind in {"heading", "paragraph", "footnote", "caption"}:
            kind = "reference"

        parsed_blocks.append({
            "id": uuid4().hex,
            "page_no": page_no,
            "order_idx": 0,
            "col_idx": col_idx,
            "bbox": matched_box,
            "block_type": kind,
            "section_path": sec_state.path,
            "source_text": source_text,
            "source_md": source_md,
            "placeholders": placeholders,
            "asset_path": asset_path,
            "merge_group_id": None,
            "merge_part": 0,
            "status": "skipped" if reference_content or kind in NON_PROSE else "pending",
            "table": table_rows,
            "caption_of": None,
        })

    if not parsed_blocks:
        raise ValueError("Vision page parser produced only empty blocks.")

    # Keep Vision reading order for text/math/tables; place native figures near their captions or same-column Y.
    combined = list(top_headers) + list(parsed_blocks)
    for fig in figures:
        fig_box = fitz.Rect(fig["bbox"])
        fig_cx = (fig_box.x0 + fig_box.x1) / 2
        insert_at = len(combined)
        for pos, blk in enumerate(combined):
            if blk["block_type"] == "caption" and "fig" in (blk.get("source_text") or "").casefold():
                cap_box = fitz.Rect(blk["bbox"])
                shared_x = min(fig_box.x1, cap_box.x1) - max(fig_box.x0, cap_box.x0)
                if shared_x > 0 and (abs(cap_box.y0 - fig_box.y1) <= 72 or abs(fig_box.y0 - cap_box.y1) <= 72):
                    insert_at = pos
                    break
            if blk["block_type"] != "header_footer":
                blk_box = fitz.Rect(blk["bbox"])
                same_band = min(fig_box.x1, blk_box.x1) - max(fig_box.x0, blk_box.x0) > 0 or fig_box.width > width * 0.55
                if same_band and blk_box.y0 > fig_box.y0 and abs((blk_box.x0 + blk_box.x1) / 2 - fig_cx) < width * 0.35:
                    insert_at = min(insert_at, pos)
        combined.insert(insert_at, fig)
    combined.extend(bottom_footers)

    bind_captions(combined)
    last_paragraph = None
    for idx, block in enumerate(combined):
        block["order_idx"] = idx
        if block["block_type"] in {"heading", "title"}:
            last_paragraph = None
        elif block["block_type"] == "paragraph":
            merge_continuation(last_paragraph, block)
            last_paragraph = block
    return combined


async def enhance_page_with_vision(
    pdf_path: Path,
    page_no: int,
    native_page: dict,
    provider: Provider,
    *,
    render_fn=None,
    state: SectionState | None = None,
) -> list[dict]:
    """Render one page image and parse it cleanly via a vision-capable provider (Codex Luna / API)."""
    timeout = max(120.0, float(getattr(provider, "timeout", 120.0) or 120.0))
    with TemporaryDirectory(prefix="paper-doc2x-vpage-") as tmp:
        image_path = Path(tmp) / f"page_{page_no}.png"
        if render_fn is not None:
            width, height = await render_fn(render_page_png, pdf_path, page_no, image_path)
        else:
            width, height = await asyncio.to_thread(render_page_png, pdf_path, page_no, image_path)
        async with asyncio.timeout(timeout):
            raw_reply = await provider.vision_ocr(image_path, "page")

    payload = extract_json(raw_reply)
    raw_blocks = payload.get("blocks")
    if not isinstance(raw_blocks, list) or not raw_blocks:
        raise ValueError("Vision page parser returned no structured blocks.")

    section_path = next(
        (b.get("section_path", "") for b in native_page.get("blocks", []) if b.get("section_path")),
        "",
    )
    return _build_vision_blocks(
        raw_blocks,
        page_no,
        native_page.get("width", width),
        native_page.get("height", height),
        native_page.get("blocks", []),
        section_path=section_path,
        state=state,
    )
