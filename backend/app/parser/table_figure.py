import inspect
import math

import pymupdf as fitz
from pymupdf.table import find_tables

from .layout import overlap_fraction, page_rect


MAX_CROP_PIXELS = 6_000_000
TABLE_OPTIONS = {"use_layout": False} if "use_layout" in inspect.signature(find_tables).parameters else {}


def crop_asset(page, box, directory, name, dpi):
    clip = fitz.Rect(box) & page_rect(page)
    if clip.is_empty:
        return None
    effective_dpi = min(dpi, max(1, int(72 * math.sqrt(MAX_CROP_PIXELS / clip.get_area()))))
    target = directory / name
    pixmap = page.get_pixmap(clip=clip * page.rotation_matrix, dpi=effective_dpi, annots=False)
    pixmap.save(target)
    return f"assets/{target.name}"


def _markdown_cell(text):
    return str(text or "").replace("\\", "\\\\").replace("|", "\\|").replace("\n", "<br>")


def table_markdown(rows):
    lines = [[_markdown_cell(cell) for cell in row] for row in rows]
    lines.insert(1, ["---"] * len(lines[0]))
    return "\n".join("| " + " | ".join(row) + " |" for row in lines)


def _contains(outer, inner, slack=0.5):
    return (outer.x0 - slack <= inner.x0 and outer.y0 - slack <= inner.y0
            and outer.x1 + slack >= inner.x1 and outer.y1 + slack >= inner.y1)


def _plausible_drawing(draw, bounds):
    rect = draw["rect"]
    return not (
        rect.get_area() >= bounds.get_area() * 0.88
        or rect.width >= bounds.width * 0.95 and rect.height <= 1
        or rect.height >= bounds.height * 0.95 and rect.width <= 1
    )


def extract_structures(page):
    """Detect tables and artwork using only the current page's native content."""
    bounds = page_rect(page)
    drawings = [d for d in page.get_drawings() if _plausible_drawing(d, bounds)]
    tables = []
    if drawings:
        # Disable optional document-layout models when the installed version exposes that flag.
        for table in page.find_tables(paths=drawings, **TABLE_OPTIONS).tables:
            if table.row_count < 2 or table.col_count < 2:
                continue
            rows = [[cell if cell is None else str(cell).strip() for cell in row] for row in table.extract()]
            if sum(bool(cell) for row in rows for cell in row) < 2:
                continue
            box = fitz.Rect(table.bbox) & bounds
            if not box.is_empty:
                tables.append((box, rows))

    figures = []
    # get_image_info enumerates displayed occurrences, including inline images.
    for image in page.get_image_info():
        box = fitz.Rect(image["bbox"]) & bounds
        if box.is_empty or min(box.width, box.height) < 12:
            continue
        if any(overlap_fraction(box, table) >= 0.85 for table, _ in tables):
            continue
        if not any(overlap_fraction(box, other) >= 0.98 and overlap_fraction(other, box) >= 0.98
                   for other in figures):
            figures.append(box)

    art_paths = [
        d for d in drawings
        if not any(_contains(table, d["rect"]) for table, _ in tables)
    ]
    if art_paths:
        for box in page.cluster_drawings(
            clip=bounds, drawings=art_paths, x_tolerance=12, y_tolerance=12
        ):
            box &= bounds
            if box.width < 40 or box.height < 40:
                continue
            if not any(overlap_fraction(box, other) >= 0.85 and overlap_fraction(other, box) >= 0.85
                       for other in figures):
                figures.append(box)

    return tables, figures


def bind_captions(blocks):
    targets = {"figure": [], "table": []}
    for block in blocks:
        if block["block_type"] in targets:
            targets[block["block_type"]].append(block)
    bound = set()
    for block in blocks:
        if block["block_type"] != "caption":
            continue
        category = "table" if block["source_text"].casefold().startswith("table") else "figure"
        caption = fitz.Rect(block["bbox"])
        options = []
        for target in targets[category]:
            rect = fitz.Rect(target["bbox"])
            shared_width = min(caption.x1, rect.x1) - max(caption.x0, rect.x0)
            gap = max(0, rect.y0 - caption.y1, caption.y0 - rect.y1)
            if target["id"] not in bound and shared_width > 0 and gap <= 64:
                options.append((gap, abs(caption.x0 - rect.x0), target["id"]))
        if options:
            block["caption_of"] = min(options)[2]
            bound.add(block["caption_of"])
