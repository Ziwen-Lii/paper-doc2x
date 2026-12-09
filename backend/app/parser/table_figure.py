from bisect import bisect_right
import inspect
import math
import re
from statistics import median

import pymupdf as fitz
from pymupdf.table import find_tables

from .layout import overlap_fraction, page_rect

FIGURE_CAPTION = re.compile(r"^fig(?:ure)?\.?\s+[A-Z]?\d+[a-z]?\s*[.:–—-]", re.I)
TABLE_CAPTION = re.compile(r"^table\s+[A-Z]?\d+[a-z]?\s*[.:–—-]", re.I)
ALGORITHM_HEADER = re.compile(r"^algorithm\s+\d+\s*[:.]", re.I)
PSEUDOCODE_ROW = re.compile(r"^(?:Require:|Ensure:|\d+:\s+(?:for|while|if|else|end|return|initialize)\b)")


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
    return str(text or "").replace("|", "\\|").replace("\n", "<br>")


def table_markdown(rows):
    if not rows or not rows[0]:
        return ""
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


PROSE_CLAUSE = re.compile(
    r"\b[a-z]{3,}(?:\s+[a-z]{2,}){4,}[,;:]?\s+(?:[A-Za-z-]{2,}\s+)*[A-Za-z-]{2,}[.?!](?:\s|$)"
)


def _has_tabular_column_gaps(block):
    gaps = 0
    for line in block["lines"]:
        line_spans = sorted((s for s in line["spans"] if s["text"].strip()), key=lambda s: s["bbox"][0])
        if len(line_spans) >= 2:
            if any(b["bbox"][0] - a["bbox"][2] >= max(10.0, a["size"] * 1.1) for a, b in zip(line_spans, line_spans[1:])):
                gaps += 1
    return gaps >= 2


def _page_text_meta(page):
    """Return raw text blocks, extracted figure/table captions, and flat spans."""
    raw_blocks = [
        b for b in page.get_text("dict", flags=fitz.TEXTFLAGS_TEXT)["blocks"] if b["type"] == 0
    ]
    captions = []
    prose_rects = []
    spans = []
    for block in raw_blocks:
        lines_txt = []
        for line in block["lines"]:
            line_s = []
            for span in line["spans"]:
                if span["text"].strip():
                    spans.append(span)
                if span["text"]:
                    line_s.append(span["text"])
            if line_s:
                lines_txt.append("".join(line_s).strip())
        txt = " ".join(lines_txt).strip()
        box = fitz.Rect(block["bbox"])
        if FIGURE_CAPTION.match(txt):
            captions.append(("figure", box))
        elif TABLE_CAPTION.match(txt):
            captions.append(("table", box))
        elif len(txt.split()) >= 12 and PROSE_CLAUSE.search(txt) and not _has_tabular_column_gaps(block):
            prose_rects.append((box, txt))
    return captions, prose_rects, spans


def _matching_caption_kind(box, captions):
    best = None
    for kind, cap in captions:
        shared = min(box.x1, cap.x1) - max(box.x0, cap.x0)
        gap = max(0, box.y0 - cap.y1, cap.y0 - box.y1)
        if shared > 0 and gap <= 64:
            intruding = 0 if (cap.y0 >= box.y1 - 3 or box.y0 >= cap.y1 - 3) else 1
            width_fit = shared / max(box.width, cap.width, 1.0)
            score = (intruding, gap, -width_fit, 0 if kind == "table" else 1)
            if best is None or score < best[0]:
                best = (score, kind)
    return best[1] if best else None


def _is_chart_table_false_positive(box, rows, captions):
    if not rows or not rows[0]:
        return True
    col_count = len(rows[0])
    non_empty = sum(1 for r in rows for c in r if c is not None and str(c).strip())
    total = max(1, len(rows) * col_count)
    non_empty_cols = sum(
        1 for c in range(col_count) if any(r[c] is not None and str(r[c]).strip() for r in rows)
    )
    if col_count >= 5 and (non_empty / total < 0.34 or non_empty_cols < col_count * 0.55):
        return True
    if _matching_caption_kind(box, captions) == "figure":
        return True
    if non_empty / total <= 0.55:
        for kind, cap in captions:
            if kind == "figure" and min(box.x1, cap.x1) - max(box.x0, cap.x0) > 0:
                if 0 <= cap.y0 - box.y1 <= 40:
                    return True
    return False


def _trimmed_span_x(span):
    x0, _, x1, _ = span["bbox"]
    txt = span["text"]
    if not txt or len(txt.strip()) == len(txt):
        return x0, x1
    n = max(1, len(txt))
    char_w = (x1 - x0) / n
    lpad = len(txt) - len(txt.lstrip())
    rpad = len(txt) - len(txt.rstrip())
    return x0 + lpad * char_w, max(x0 + lpad * char_w + 0.5, x1 - rpad * char_w)


def _rows_from_booktabs_spans(inside, box):
    if len(inside) < 4:
        return []
    base_size = median(s["size"] for s in inside)
    anchors = [s for s in inside if s["size"] >= base_size * 0.85] or inside
    anchors.sort(key=lambda s: (s["origin"][1], s["bbox"][0]))
    row_groups = []
    for span in anchors:
        if not row_groups or abs(span["origin"][1] - row_groups[-1]["y"]) > max(3.5, base_size * 0.45):
            row_groups.append({"y": span["origin"][1], "spans": [span]})
        else:
            row_groups[-1]["spans"].append(span)
    if len(row_groups) < 2:
        return []
    anchor_ids = {id(s) for s in anchors}
    for span in inside:
        if id(span) in anchor_ids:
            continue
        nearest = min(row_groups, key=lambda g: abs(span["origin"][1] - g["y"]))
        nearest["spans"].append(span)

    row_segments = []
    for group in row_groups:
        spans = sorted(group["spans"], key=lambda s: s["bbox"][0])
        segs = []
        for s in spans:
            sx0, sx1 = _trimmed_span_x(s)
            txt = s["text"].strip()
            if not txt:
                continue
            lead_space = s["text"][:1].isspace()
            if segs and not lead_space and sx0 - segs[-1][1] <= max(2.0, s["size"] * 0.28):
                segs[-1][1] = max(segs[-1][1], sx1)
                segs[-1][2] += (" " if sx0 - segs[-1][3] > max(1.1, s["size"] * 0.15) else "") + txt
                segs[-1][3] = sx1
            else:
                segs.append([sx0, sx1, txt, sx1])
        cleaned = [(x0, x1, t) for x0, x1, t, _ in segs if t]
        if cleaned:
            row_segments.append(cleaned)

    if row_segments:
        first_line = " ".join(t for _, _, t in row_segments[0])
        pseudo_count = sum(1 for segs in row_segments if PSEUDOCODE_ROW.match(" ".join(t for _, _, t in segs)))
        if ALGORITHM_HEADER.match(first_line) or pseudo_count >= 2:
            return []

    box_center = (box.x0 + box.x1) / 2
    # Ignore single centered sub-panel banner rows when projecting column gutters.
    col_segs = [
        segs for segs in row_segments
        if not (len(segs) == 1 and abs((segs[0][0] + segs[0][1]) / 2 - box_center) <= box.width * 0.15)
    ] or row_segments

    intervals = []
    for x0, x1 in sorted((x0, x1) for segs in col_segs for x0, x1, _ in segs):
        if intervals and x0 <= intervals[-1][1] + 0.6:
            intervals[-1][1] = max(intervals[-1][1], x1)
        else:
            intervals.append([x0, x1])
    min_divider = max(2.2, base_size * 0.25)
    dividers = [
        (a[1] + b[0]) / 2
        for a, b in zip(intervals, intervals[1:])
        if b[0] - a[1] >= min_divider
    ]
    if dividers:
        col_count = len(dividers) + 1
        rows = []
        for segs in row_segments:
            row = [""] * col_count
            for x0, x1, txt in segs:
                col = bisect_right(dividers, (x0 + x1) / 2)
                row[col] = (row[col] + " " + txt).strip() if row[col] else txt
            if any(row):
                rows.append(row)
        return rows if (len(rows) >= 2 and col_count >= 2) else []

    multi = [len(segs) for segs in row_segments if len(segs) >= 2]
    if len(multi) >= 2:
        max_cols = max(multi)
        return [
            [segs[c][2] if c < len(segs) else "" for c in range(max_cols)]
            for segs in row_segments
        ]
    return []


def _booktabs_tables(page, drawings, bounds, existing_tables, captions=None, prose_rects=None, raw_spans=None, raster_boxes=None):
    """Detect academic three-line (booktabs) tables built solely from horizontal rules."""
    if captions is None or prose_rects is None or raw_spans is None:
        captions, prose_rects, raw_spans = _page_text_meta(page)
    if not raw_spans:
        return []
    raster_boxes = raster_boxes or []

    raw_rules = sorted(
        (
            fitz.Rect(d["rect"]) & bounds
            for d in drawings
            if d["rect"].height <= 2.8 and d["rect"].width >= min(100.0, bounds.width * 0.16)
        ),
        key=lambda r: (round(r.y0, 1), r.x0),
    )
    # Coalesce multi-segment \cmidrule segments on the same Y without crossing page column gutters.
    max_cmid_gap = max(12.0, bounds.width * 0.022)
    rules = []
    for r in raw_rules:
        same_y = rules and abs(r.y0 - rules[-1].y0) <= 2.0
        horiz_gap = max(0.0, r.x0 - rules[-1].x1, rules[-1].x0 - r.x1) if same_y else 999.0
        if same_y and horiz_gap <= max_cmid_gap:
            rules[-1] = rules[-1] | r
        else:
            rules.append(r)
    rules = [r for r in rules if r.width >= bounds.width * 0.22]
    if len(rules) < 2:
        return []

    def _separated_by_caption_or_prose(top_rule, bot_rule):
        x0 = min(top_rule.x0, bot_rule.x0)
        x1 = max(top_rule.x1, bot_rule.x1)
        for _, cap in captions:
            if cap.y0 >= top_rule.y1 - 2 and cap.y1 <= bot_rule.y0 + 2:
                if min(x1, cap.x1) - max(x0, cap.x0) > 8:
                    return True
        for pbox, _ in prose_rects:
            if pbox.y0 >= top_rule.y1 - 1 and pbox.y1 <= bot_rule.y0 + 1:
                shared = min(x1, pbox.x1) - max(x0, pbox.x0)
                if shared >= (x1 - x0) * 0.34:
                    return True
        return False

    clusters = []
    for rule in rules:
        placed = False
        for cluster in reversed(clusters):
            ref = cluster[-1]
            x_overlap = min(ref.x1, rule.x1) - max(ref.x0, rule.x0)
            min_w = max(1.0, min(ref.width, rule.width))
            if (x_overlap / min_w >= 0.72 and 0 <= rule.y0 - ref.y1 <= 320
                    and rule.y1 - cluster[0].y0 <= 580
                    and not _separated_by_caption_or_prose(ref, rule)):
                cluster.append(rule)
                placed = True
                break
        if not placed:
            clusters.append([rule])

    detected = []
    for cluster in clusters:
        if len(cluster) < 2:
            continue
        box = fitz.Rect(
            min(r.x0 for r in cluster),
            min(r.y0 for r in cluster),
            max(r.x1 for r in cluster),
            max(r.y1 for r in cluster),
        ) & bounds
        if box.height < 26 or box.width < bounds.width * 0.22:
            continue
        if _matching_caption_kind(box, captions) == "figure":
            continue
        if any(overlap_fraction(rb, box) >= 0.55 for rb in raster_boxes):
            continue
        if any(overlap_fraction(box, tbox) > 0.35 or overlap_fraction(tbox, box) > 0.35 for tbox, _ in existing_tables):
            continue
        inside = [s for s in raw_spans if _contains(box, fitz.Rect(s["bbox"]), slack=3.0)]
        rows = _rows_from_booktabs_spans(inside, box)
        if rows:
            detected.append((box, rows))
    return detected


def _consolidate_figures(candidates, tables, captions, prose_rects):
    """Merge overlapping/composite sub-figures and drop stray micro-icons."""
    boxes = [fitz.Rect(b) for b in candidates if not b.is_empty]

    def _blocked_by_content(merged):
        if any(overlap_fraction(tbox, merged) > 0.25 or overlap_fraction(merged, tbox) > 0.25 for tbox, _ in tables):
            return True
        for pbox, _ in prose_rects:
            if (pbox & merged).get_area() > min(pbox.get_area(), merged.get_area()) * 0.20:
                return True
        return False

    def _nearest_figure_caption(box):
        matches = []
        for index, (kind, cap) in enumerate(captions):
            if kind != "figure":
                continue
            shared_width = min(box.x1, cap.x1) - max(box.x0, cap.x0)
            gap = max(0, cap.y0 - box.y1, box.y0 - cap.y1)
            if shared_width > 0 and gap <= 56:
                matches.append((gap, -shared_width, index))
        return min(matches)[2] if matches else None

    def _same_caption(a, b, x_gap, y_gap):
        i = _nearest_figure_caption(a)
        if i is None or i != _nearest_figure_caption(b):
            return False
        if x_gap <= 28 and y_gap <= 28:
            return True

        # Aligned panels often leave room for tick labels between their plot
        # bounds. The closest caption must describe both panels on the same side.
        _, caption = captions[i]
        same_side = max(a.y1, b.y1) <= caption.y0 or min(a.y0, b.y0) >= caption.y1
        y_overlap = min(a.y1, b.y1) - max(a.y0, b.y0)
        max_gap = min(48, min(a.width, b.width) * 0.65)
        return same_side and y_overlap >= min(a.height, b.height) * 0.65 and x_gap <= max_gap

    changed = True
    while changed:
        changed = False
        for i in range(len(boxes)):
            if changed:
                break
            for j in range(i + 1, len(boxes)):
                a, b = boxes[i], boxes[j]
                inter = a & b
                contained = (not inter.is_empty) and (
                    overlap_fraction(a, b) >= 0.45 or overlap_fraction(b, a) >= 0.45
                )
                x_gap = max(0, b.x0 - a.x1, a.x0 - b.x1)
                y_gap = max(0, b.y0 - a.y1, a.y0 - b.y1)
                touching = x_gap <= 8 and y_gap <= 8
                same_cap = _same_caption(a, b, x_gap, y_gap)
                if contained or touching or same_cap:
                    merged = a | b
                    if contained or not _blocked_by_content(merged):
                        boxes[i] = merged
                        boxes.pop(j)
                        changed = True
                        break

    return [b for b in boxes if min(b.width, b.height) >= 28 and b.get_area() >= 900]


def extract_structures(page):
    """Detect tables and artwork using only the current page's native content."""
    bounds = page_rect(page)
    captions, prose_rects, raw_spans = _page_text_meta(page)
    drawings = [d for d in page.get_drawings() if _plausible_drawing(d, bounds)]
    raster_boxes = [
        fitz.Rect(img["bbox"]) & bounds
        for img in page.get_image_info()
        if not (fitz.Rect(img["bbox"]) & bounds).is_empty
    ]
    tables = []
    if drawings:
        # find_tables operates in displayed coordinates; temporarily derotate rotated pages
        # so drawings (unrotated) and table extraction share the same coordinate space.
        rotation = page.rotation
        if rotation:
            page.set_rotation(0)
        try:
            # Disable optional document-layout models when the installed version exposes that flag.
            for table in page.find_tables(paths=drawings, **TABLE_OPTIONS).tables:
                if table.row_count < 2 or table.col_count < 2:
                    continue
                rows = [[cell if cell is None else str(cell).strip() for cell in row] for row in table.extract()]
                if sum(bool(cell) for row in rows for cell in row) < 2:
                    continue
                box = fitz.Rect(table.bbox) & bounds
                if box.is_empty or _is_chart_table_false_positive(box, rows, captions):
                    continue
                tables.append((box, rows))
        finally:
            if rotation:
                page.set_rotation(rotation)
        tables.extend(_booktabs_tables(page, drawings, bounds, tables, captions, prose_rects, raw_spans, raster_boxes))

    fig_candidates = []
    # get_image_info enumerates displayed occurrences, including inline images.
    for box in raster_boxes:
        if min(box.width, box.height) < 12:
            continue
        if any(overlap_fraction(box, table) >= 0.85 for table, _ in tables):
            continue
        fig_candidates.append(box)

    art_paths = [
        d for d in drawings
        if not any(_contains(table, d["rect"], slack=2.5) for table, _ in tables)
    ]
    if art_paths:
        for box in page.cluster_drawings(
            clip=bounds, drawings=art_paths, x_tolerance=8, y_tolerance=8
        ):
            box &= bounds
            if box.width < 40 or box.height < 40:
                continue
            fig_candidates.append(box)

    # Also filter any booktabs table enclosed inside a composite raster+vector diagram.
    figures = _consolidate_figures(fig_candidates, tables, captions, prose_rects)
    tables = [
        (tbox, rows)
        for tbox, rows in tables
        if not any(
            overlap_fraction(tbox, fbox) >= 0.70 and any(overlap_fraction(rb, fbox) >= 0.5 for rb in raster_boxes)
            for fbox in figures
        )
    ]
    figures = _consolidate_figures(fig_candidates, tables, captions, prose_rects)
    return tables, figures


def bind_captions(blocks):
    targets = {"figure": [], "table": []}
    captions = []
    for block in blocks:
        if block["block_type"] in targets:
            targets[block["block_type"]].append(block)
        elif block["block_type"] == "caption":
            captions.append(block)

    edges = []
    for cap_idx, block in enumerate(captions):
        category = "table" if block["source_text"].casefold().startswith("table") else "figure"
        caption = fitz.Rect(block["bbox"])
        for target in targets[category]:
            rect = fitz.Rect(target["bbox"])
            shared_width = min(caption.x1, rect.x1) - max(caption.x0, rect.x0)
            gap = max(0, rect.y0 - caption.y1, caption.y0 - rect.y1)
            if shared_width > 0 and gap <= 64:
                edges.append((gap, abs(caption.x0 - rect.x0), cap_idx, target["id"]))

    bound_caps = set()
    bound_targets = set()
    for _, _, cap_idx, target_id in sorted(edges):
        if cap_idx in bound_caps or target_id in bound_targets:
            continue
        captions[cap_idx]["caption_of"] = target_id
        bound_caps.add(cap_idx)
        bound_targets.add(target_id)
