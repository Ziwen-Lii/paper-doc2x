from bisect import bisect_right
from collections import Counter
from math import ceil
import re

import pymupdf as fitz


def page_rect(page):
    """Text and drawing coordinates use the page's unrotated crop box."""
    return page.rect * page.derotation_matrix


def overlap_fraction(inner, outer):
    area = inner.get_area()
    return (inner & outer).get_area() / area if area else 0.0


def running_head_key(text, box, height):
    if box[3] <= height * 0.08:
        zone = "top"
    elif box[1] >= height * 0.92:
        zone = "bottom"
    else:
        return None
    text = " ".join(text.casefold().split())
    if not text:
        return None
    return zone, re.sub(r"\d+", "#", text)


def recurring_running_heads(doc):
    counts = Counter()
    for page in doc:
        height = page_rect(page).height
        keys = {
            running_head_key(block[4], block[:4], height)
            for block in page.get_text("blocks", flags=fitz.TEXTFLAGS_TEXT)
        }
        counts.update(keys - {None})

    threshold = min(3, max(2, ceil(doc.page_count * 0.3)))
    return {key for key, count in counts.items() if count >= threshold}


def _vertical_extent(blocks):
    return min(b["bbox"][1] for b in blocks), max(b["bbox"][3] for b in blocks)


def _is_centered_banner(block, width, content):
    x0, y0, x1, y1 = block["bbox"]
    if x1 - x0 > width * 0.56:
        return True
    center = (x0 + x1) / 2
    if not (x0 < width * 0.48 and x1 > width * 0.52 and abs(center - width / 2) <= width * 0.12):
        return False
    if block["block_type"] in {"title", "heading"}:
        return True
    # Centered Page-1 frontmatter (authors, "Anonymous submission") has no sibling column alongside it.
    return not any(
        other is not block
        and min(y1, other["bbox"][3]) - max(y0, other["bbox"][1]) > 2.0
        for other in content
    )


def _gutters(blocks, width, content):
    types = {"paragraph", "heading", "title", "reference"}
    seeds = [
        b for b in blocks
        if b["block_type"] in types
        and not _is_centered_banner(b, width, content)
        and b["bbox"][2] - b["bbox"][0] >= width * 0.10
    ]
    if len(seeds) < 2:
        return []

    # Find uncovered strips in the projection of the text boxes onto the X axis.
    intervals = []
    for start, end in sorted((b["bbox"][0], b["bbox"][2]) for b in seeds):
        if intervals and start <= intervals[-1][1]:
            intervals[-1][1] = max(end, intervals[-1][1])
        else:
            intervals.append([start, end])

    candidates = []
    for first, second in zip(intervals, intervals[1:]):
        gap = second[0] - first[1]
        if gap < max(8.0, width * 0.013):
            continue
        x = (first[1] + second[0]) / 2
        if not width * 0.20 <= x <= width * 0.80:
            continue
        left = [b for b in seeds if b["bbox"][2] <= x]
        right = [b for b in seeds if b["bbox"][0] >= x]
        left_top, left_bottom = _vertical_extent(left)
        right_top, right_bottom = _vertical_extent(right)
        if min(left_bottom, right_bottom) >= max(left_top, right_top):
            candidates.append((gap, x))
    return sorted(x for _, x in sorted(candidates, reverse=True)[:2])


def _order_band(band, width, content):
    dividers = _gutters(band, width, content)
    for block in band:
        x0, _, x1, _ = block["bbox"]
        block["col_idx"] = bisect_right(dividers, (x0 + x1) / 2)
    return sorted(band, key=lambda b: (b["col_idx"], b["bbox"][1], b["bbox"][0]))


def reading_order(blocks, width, height):
    ordered = sorted(blocks, key=lambda b: (b["bbox"][1], b["bbox"][0]))
    headers = []
    footers = []
    content = []
    for block in ordered:
        if block["block_type"] == "header_footer":
            (headers if block["bbox"][3] <= height * 0.08 else footers).append(block)
        else:
            content.append(block)
    band = []
    result = headers
    for block in content:
        if _is_centered_banner(block, width, content):
            result.extend(_order_band(band, width, content))
            band = []
            result.append(block)
        else:
            band.append(block)
    result.extend(_order_band(band, width, content))
    result.extend(footers)
    return result
