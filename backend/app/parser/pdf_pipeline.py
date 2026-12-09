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
from .math_guard import PROSE_PHRASE, NativeText, display_markdown, display_regions, extract_text, protect_inline
from .merger import merge_continuation
from .table_figure import bind_captions, crop_asset, extract_structures, table_markdown


REFERENCES = re.compile(r"^(?:\d+(?:\.\d+)*\.?\s*)?(?:references|bibliography|works cited)\s*[.:]?\s*$", re.I)
APPENDIX = re.compile(r"^(?:\d+(?:\.\d+)*\.?\s*)?appendi(?:x|ces)\b", re.I)
POST_REFERENCE_HEADING = re.compile(
    r"^(?:supplementary\s+material|broader\s+impact|ethics\s+statement|reproducibility\s+statement|"
    r"checklist|neurips\s+paper\s+checklist|impact\s+statement)\b",
    re.I,
)
APPENDIX_LABEL = re.compile(r"^([A-Z](?:\.\d+)*)\.?\s+[A-Z][\w-]*(?:\s+\S+)*$")
CAPTION = re.compile(r"^(?:fig(?:ure)?\.?|table)\s+[A-Z]?\d+(?:\.\d+)*[a-z]?\s*[.:–—-]", re.I)
NUMBERED_HEADING = re.compile(r"^(\d+(?:\.\d+)*)\.?\s+[A-Z]")
NAMED_HEADINGS = {
    "abstract", "introduction", "background", "related work", "method", "methods",
    "methodology", "materials and methods", "results", "experiments", "evaluation",
    "discussion", "limitations", "conclusion", "conclusions", "acknowledgments",
    "acknowledgements", "supplementary material",
}
PSEUDOCODE_LINE = re.compile(r"^(?:\d+:|Require:|Ensure:)\s*")
AUTHOR_OR_SUBTITLE = re.compile(
    r"(?:anonymous submission|\buniversity\b|\binstitute\b|\bdepartment\b|\blaboratory\b|"
    r"[a-z]{2,}[*†‡§]+(?:,|\s|$)|[a-z]{2,}[1-9](?:,[1-9*†‡§]+)+(?:\s|$))",
    re.I,
)
TABLE_HEADER_GLYPH = re.compile(r"[↑↓%]|\(avg\.?\)", re.I)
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

    def seed_path(self, path: str) -> None:
        """Restore a stored section path, including skipped numbering levels."""
        self.headings.clear()
        for part in path.split(" / "):
            if heading := part.strip():
                self.add_heading(heading)
        self.in_references = bool(self.headings and REFERENCES.fullmatch(self.headings[-1][1]))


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


def _visual_lines(lines, body_size):
    """Merge horizontal line fragments sharing the same visual baseline."""
    sorted_lines = sorted(lines, key=lambda l: ((l["bbox"][1] + l["bbox"][3]) / 2, l["bbox"][0]))
    vlines = []
    tol = max(2.2, body_size * 0.28)
    for line in sorted_lines:
        spans = [s for s in line["spans"] if s["text"]]
        if not spans:
            continue
        mid_y = (line["bbox"][1] + line["bbox"][3]) / 2
        if (vlines and abs(line["dir"][1]) <= 0.1 and abs(vlines[-1]["dir"][1]) <= 0.1
                and abs(mid_y - vlines[-1]["_y"]) <= tol):
            cur = vlines[-1]
            cur["spans"].extend(spans)
            cur["spans"].sort(key=lambda s: s["bbox"][0])
            b, lb = cur["bbox"], line["bbox"]
            cur["bbox"] = (min(b[0], lb[0]), min(b[1], lb[1]), max(b[2], lb[2]), max(b[3], lb[3]))
            cur["_y"] = (cur["bbox"][1] + cur["bbox"][3]) / 2
        else:
            vlines.append({
                "_y": mid_y,
                "bbox": tuple(line["bbox"]),
                "dir": line["dir"],
                "spans": sorted(spans, key=lambda s: s["bbox"][0]),
            })
    for vline in vlines:
        vline.pop("_y", None)
    return vlines


def _text_kind(text, block, size, body_size, height, page_no, width):
    lines = _visual_lines(block["lines"], body_size)
    spans = [s for line in lines for s in line["spans"] if len(s["text"].strip()) >= 3]
    short = len(text.split()) <= 15 and len(lines) <= 3 and not re.search(r"[.?!;]$", text)
    heading_name = text.casefold().strip(":")
    if CAPTION.match(text):
        return "caption"
    if REFERENCES.match(text) or (short and (APPENDIX.match(text) or POST_REFERENCE_HEADING.match(text))) or heading_name == "abstract" or (
        heading_name in NAMED_HEADINGS and size >= body_size * 0.93
    ):
        return "heading"

    x0, y0, x1, _ = block["bbox"]
    if (page_no == 1 and y0 < height * 0.42 and not NUMBERED_HEADING.match(text)
            and heading_name != "abstract"):
        if (size >= body_size * 1.30 and len(text.split()) >= 3
                and (x1 - x0 >= width * 0.43 or size >= body_size * 1.55)
                and not AUTHOR_OR_SUBTITLE.search(text)):
            return "title"
        if AUTHOR_OR_SUBTITLE.search(text):
            return "paragraph"
    styled_chars = sum(len(s["text"]) for s in spans if s["flags"] & fitz.TEXT_FONT_BOLD)
    bold = styled_chars >= len(text) * 0.65
    if short and NUMBERED_HEADING.match(text):
        return "heading"
    appendix = APPENDIX_LABEL.match(text)
    if short and appendix and ("." in appendix[1] or bold or size >= body_size * 1.14):
        return "heading"
    has_words = bool(re.search(r"[A-Za-z]{2,}(?:\s+[A-Za-z]{2,})+", text))
    descriptive = (
        short and has_words and ":" not in text
        and not TABLE_HEADER_GLYPH.search(text)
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
        if NUMBERED_HEADING.match(text) or text.casefold().strip(":") in NAMED_HEADINGS:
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
            # Shared axes on a wide composite can sit outside the panel-width
            # gap. Other labels stay below typical adjacent column gutters.
            side_gap = 18 if rotated and figure.width >= bounds.width * 0.45 else 12
            if (x_gap == 0 and y_gap <= 19) or (y_gap == 0 and x_gap <= side_gap):
                candidates.append((x_gap + y_gap, index))
        if candidates:
            _, index = min(candidates)
            expanded[index] = (expanded[index] | box) & bounds
    return expanded


def _split_heading_blocks(raw, body_size, bounds):
    """Separate standalone bold section/subsection headings packed into a prose block."""
    def _line_stats(vline):
        txt, _, _ = extract_text([vline])
        non_space = [(s["text"].strip(), s["size"], s["flags"]) for s in vline["spans"] if s["text"].strip()]
        total_chars = sum(len(t) for t, _, _ in non_space) or 1
        bold_chars = sum(len(t) for t, _, fl in non_space if fl & fitz.TEXT_FONT_BOLD)
        regular_prose = sum(
            len(t) for t, sz, fl in non_space
            if not (fl & fitz.TEXT_FONT_BOLD) and sz <= body_size * 1.04 and any(c.isalpha() for c in t)
        )
        max_sz = max((sz for _, sz, _ in non_space), default=body_size)
        min_sz = min((sz for _, sz, _ in non_space), default=body_size)
        return txt, bold_chars / total_chars, regular_prose, max_sz, min_sz

    out = []
    for item in raw:
        if any(abs(line["dir"][1]) > 0.1 for line in item["lines"]):
            out.append(item)
            continue
        vlines = _visual_lines(item["lines"], body_size)
        while len(vlines) >= 2:
            stats = [_line_stats(vl) for vl in vlines]
            split_k = 0
            max_k = min(3, len(vlines) - 1)
            for k in range(1, max_k + 1):
                head_stats = stats[:k]
                if any(br < 0.75 or reg > 0 or min_s < body_size * 0.95 for _, br, reg, _, min_s in head_stats):
                    break
                if k > 1:
                    first_sz = head_stats[0][3]
                    cur_txt, _, _, cur_sz, _ = head_stats[-1]
                    if cur_sz < first_sz - 0.5 or NUMBERED_HEADING.match(cur_txt) or APPENDIX_LABEL.match(cur_txt):
                        break
                prefix_text = " ".join(s[0] for s in head_stats).strip()
                if not prefix_text or len(prefix_text.split()) > 15 or prefix_text.endswith((".", "?", "!", ";")):
                    break
                prefix_max = max(s[3] for s in head_stats)
                looks_heading = (
                    prefix_max >= body_size * 1.06
                    or bool(NUMBERED_HEADING.match(prefix_text))
                    or bool(APPENDIX_LABEL.match(prefix_text))
                    or prefix_text.casefold().strip(":") in NAMED_HEADINGS
                    or bool(REFERENCES.match(prefix_text))
                )
                if not looks_heading:
                    continue
                next_txt, next_br, next_reg, next_max, _ = stats[k]
                clean_break = (
                    next_reg > 0
                    or next_br < 0.65
                    or next_max <= prefix_max - 0.5
                    or bool(NUMBERED_HEADING.match(next_txt))
                    or bool(APPENDIX_LABEL.match(next_txt))
                )
                if clean_break:
                    split_k = k
            if not split_k:
                break
            head_lines = vlines[:split_k]
            hbox = fitz.Rect(head_lines[0]["bbox"])
            for hl in head_lines[1:]:
                hbox |= fitz.Rect(hl["bbox"])
            out.append({**item, "bbox": tuple(hbox), "lines": head_lines})
            vlines = vlines[split_k:]
        if vlines:
            rbox = fitz.Rect(vlines[0]["bbox"])
            for vl in vlines[1:]:
                rbox |= fitz.Rect(vl["bbox"])
            out.append({**item, "bbox": tuple(rbox), "lines": vlines})
    return _merge_split_headings(out, body_size)


def _merge_split_headings(raw, body_size):
    """Merge multi-line bold section titles split across two PyMuPDF blocks at a wrap boundary."""
    if len(raw) < 2:
        return raw

    def _heading_meta(item):
        if any(abs(line["dir"][1]) > 0.1 for line in item["lines"]):
            return None
        txt, _, _ = extract_text(item["lines"])
        if not txt or len(txt.split()) > 12 or txt.endswith((".", "?", "!", ";", ":")):
            return None
        spans = [s for line in item["lines"] for s in line["spans"] if s["text"].strip()]
        if not spans:
            return None
        total = sum(len(s["text"].strip()) for s in spans) or 1
        bold = sum(len(s["text"].strip()) for s in spans if s["flags"] & fitz.TEXT_FONT_BOLD)
        max_sz = max(s["size"] for s in spans)
        if bold / total < 0.78 or max_sz < body_size * 1.04:
            return None
        return txt, max_sz

    ordered = sorted(raw, key=lambda b: (b["bbox"][1], b["bbox"][0]))
    merged = []
    for item in ordered:
        cur_meta = _heading_meta(item)
        if cur_meta and not (NUMBERED_HEADING.match(cur_meta[0]) or APPENDIX_LABEL.match(cur_meta[0])
                             or cur_meta[0].casefold().strip(":") in NAMED_HEADINGS):
            ax0, ay0, ax1, ay1 = item["bbox"]
            matched_idx = None
            for idx in range(len(merged) - 1, -1, -1):
                prev = merged[idx]
                bx0, _, bx1, by1 = prev["bbox"]
                if min(ax1, bx1) - max(ax0, bx0) <= 10:
                    continue
                prev_meta = _heading_meta(prev)
                if (prev_meta and abs(prev_meta[1] - cur_meta[1]) < 0.4
                        and -2.0 <= ay0 - by1 <= max(4.0, cur_meta[1] * 0.65)
                        and len((prev_meta[0] + " " + cur_meta[0]).split()) <= 15):
                    matched_idx = idx
                break
            if matched_idx is not None:
                prev = merged[matched_idx]
                pbox = fitz.Rect(prev["bbox"]) | fitz.Rect(item["bbox"])
                merged[matched_idx] = {**prev, "bbox": tuple(pbox), "lines": prev["lines"] + item["lines"]}
                continue
        merged.append(item)
    return merged


def _coalesce_overlapping_raw(raw, body_size, bounds, running_heads, structures, page_no=0):
    """Merge PyMuPDF prose blocks split across tall inline math/subscripts and rebuild lines."""
    if len(raw) < 2:
        return raw

    def _is_special(item, idx):
        text, _, math_chars = extract_text(item["lines"])
        if not text:
            return True
        box = fitz.Rect(item["bbox"])
        if running_head_key(text, box, bounds.height) in running_heads or _is_margin_stamp(text, item, bounds):
            return True
        if any(overlap_fraction(box, s) > 0.80 for s in structures):
            return True
        size = _max_size(item)
        kind = _text_kind(text, item, size, body_size, bounds.height, page_no, bounds.width)
        if kind in {"title", "heading", "caption", "footnote"}:
            return True
        # Leave centered non-prose fragments untouched for display_regions(), unless they overlap prose on the same lines.
        if not PROSE_PHRASE.search(text) and math_chars >= 2:
            x_center = (box.x0 + box.x1) / 2
            if abs(x_center - bounds.width / 2) <= bounds.width * 0.16 and box.width < bounds.width * 0.55:
                overlaps_prose = any(
                    j != idx and (min(box.y1, raw_box.y1) - max(box.y0, raw_box.y0) > 1.0)
                    and (min(box.x1, raw_box.x1) - max(box.x0, raw_box.x0) > 8.0)
                    for j, other in enumerate(ordered)
                    for raw_box in (fitz.Rect(other["bbox"]),)
                    if (raw_box.width >= bounds.width * 0.35 or PROSE_PHRASE.search(extract_text(other["lines"])[0]))
                )
                if not overlaps_prose:
                    return True
        return False

    ordered = sorted(raw, key=lambda b: (b["bbox"][1], b["bbox"][0]))
    special_flags = [_is_special(item, idx) for idx, item in enumerate(ordered)]

    def _can_merge(a, b):
        ax0, ay0, ax1, ay1 = a["bbox"]
        bx0, by0, bx1, by1 = b["bbox"]
        # Never merge across horizontal column gaps.
        x_overlap = min(ax1, bx1) - max(ax0, bx0)
        if x_overlap <= 8:
            return False
        y_overlap = min(ay1, by1) - max(ay0, by0)
        if y_overlap > 0.5:
            return True
        y_gap = by0 - ay1
        if 0 <= y_gap <= body_size * 0.25:
            # Merge a tight following split line if previous block did not clearly end a paragraph.
            a_text, _, _ = extract_text(a["lines"])
            b_text, _, _ = extract_text(b["lines"])
            a_last_line = a["lines"][-1]["bbox"] if a["lines"] else a["bbox"]
            a_width = max(1.0, ax1 - ax0)
            last_ratio = (a_last_line[2] - a_last_line[0]) / a_width
            if not a_text.rstrip().endswith((".", "?", "!", ":", ";")) or last_ratio >= 0.80:
                if b_text and (b_text[0].islower() or b_text[0] in ",.;:)]}" or (by1 - by0) < body_size * 1.9):
                    return True
        return False

    groups = []
    for item, is_spec in zip(ordered, special_flags):
        if is_spec or not groups:
            groups.append(([item], is_spec))
            continue
        ax0, _, ax1, _ = item["bbox"]
        target_idx = None
        for idx in range(len(groups) - 1, -1, -1):
            prev_items, prev_spec = groups[idx]
            merged_box = fitz.Rect(prev_items[0]["bbox"])
            for pi in prev_items[1:]:
                merged_box |= fitz.Rect(pi["bbox"])
            x_overlap = min(merged_box.x1, ax1) - max(merged_box.x0, ax0)
            if x_overlap <= 8:
                continue
            if prev_spec:
                break
            synthetic = {"bbox": tuple(merged_box), "lines": prev_items[-1]["lines"]}
            if _can_merge(synthetic, item):
                target_idx = idx
            break
        if target_idx is not None:
            groups[target_idx][0].append(item)
        else:
            groups.append(([item], is_spec))

    rebuilt = []
    for items, _ in groups:
        if len(items) == 1:
            rebuilt.append(items[0])
            continue
        all_spans = [
            span for item in items for line in item["lines"] for span in line["spans"]
            if span["text"]
        ]
        if not all_spans:
            continue
        # Anchor line baselines on full-size spans first so superscripts/subscripts snap to their parent line.
        anchor_spans = [s for s in all_spans if s["size"] >= body_size * 0.86] or all_spans
        anchor_spans.sort(key=lambda s: (s["origin"][1], s["bbox"][0]))
        lines = []
        for span in anchor_spans:
            if not lines or abs(span["origin"][1] - lines[-1]["_y"]) > body_size * 0.45:
                lines.append({
                    "_y": span["origin"][1],
                    "bbox": list(span["bbox"]),
                    "dir": (1.0, 0.0),
                    "spans": [span],
                })
            else:
                lines[-1]["spans"].append(span)
                b = lines[-1]["bbox"]
                sb = span["bbox"]
                lines[-1]["bbox"] = [min(b[0], sb[0]), min(b[1], sb[1]), max(b[2], sb[2]), max(b[3], sb[3])]
        if len(anchor_spans) < len(all_spans):
            anchor_ids = {id(s) for s in anchor_spans}
            for span in all_spans:
                if id(span) in anchor_ids:
                    continue
                target = min(lines, key=lambda line: abs(span["origin"][1] - line["_y"]))
                target["spans"].append(span)
                b = target["bbox"]
                sb = span["bbox"]
                target["bbox"] = [min(b[0], sb[0]), min(b[1], sb[1]), max(b[2], sb[2]), max(b[3], sb[3])]
        for line in lines:
            line.pop("_y", None)
            line["spans"].sort(key=lambda s: s["bbox"][0])
            line["bbox"] = tuple(line["bbox"])
        box = fitz.Rect(items[0]["bbox"])
        for item in items[1:]:
            box |= fitz.Rect(item["bbox"])
        rebuilt.append({**items[0], "bbox": tuple(box), "lines": lines})
    return rebuilt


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
    raw = _split_heading_blocks(raw, body_size, rect)
    raw = _coalesce_overlapping_raw(raw, body_size, rect, running_heads, structures, page_no=page_no)
    raw = [{**item, "number": idx} for idx, item in enumerate(raw)]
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
        line_texts = [extract_text([vl])[0] for vl in _visual_lines(item["lines"], body_size)]
        pseudocode = kind == "paragraph" and sum(1 for lt in line_texts if PSEUDOCODE_LINE.match(lt)) >= 2
        if pseudocode:
            joined = "\n".join(lt for lt in line_texts if lt)
            markdown, placeholders = protect_inline(joined, [])
            markdown = markdown.replace("\n", "  \n")
            blocks.append(_block(page_no, box, kind, joined, markdown, placeholders=placeholders))
        else:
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
    last_paragraph = None
    for index, block in enumerate(blocks):
        block["order_idx"] = index
        kind = block["block_type"]
        if kind == "header_footer":
            continue
        text = block["source_text"]
        if kind == "heading":
            appendix = APPENDIX.match(text) or POST_REFERENCE_HEADING.match(text) or (
                APPENDIX_LABEL.match(text) and not text.endswith((".", "?", "!", ";"))
            )
            if appendix:
                state.in_references = False
            if REFERENCES.match(text):
                state.in_references = True
            if not state.in_references or REFERENCES.match(text):
                state.add_heading(text)
            last_paragraph = None
        if kind == "title":
            if state.title_found:
                block["block_type"] = "heading"
                state.add_heading(text)
            state.title_found = True
            last_paragraph = None
        if state.in_references and not REFERENCES.match(text):
            if kind in {"heading", "paragraph", "footnote", "caption"}:
                block["block_type"] = "reference"
            block["status"] = "skipped"
        block["section_path"] = state.path
        if block["block_type"] == "paragraph":
            merge_continuation(last_paragraph, block)
            last_paragraph = block

    return {
        "page_no": page_no, "width": rect.width, "height": rect.height,
        "rotation": page.rotation, "blocks": blocks,
    }


def _boundary(blocks, direction):
    """Return the first/last prose paragraph on a page, skipping intervening floats and headers."""
    seq = reversed(blocks) if direction == "last" else blocks
    skip_types = {"header_footer", "figure", "table", "caption", "footnote", "display_math"}
    return next((b for b in seq if b["block_type"] not in skip_types), None)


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
