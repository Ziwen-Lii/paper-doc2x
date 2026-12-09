from collections import defaultdict
from functools import lru_cache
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
INLINE = re.compile(r"(?<!\\)\$([^$\n]+?)\$|\\\((.+?)\\\)|\*\*([^*\n]+)\*\*|(?<!\*)\*([^*\n]+)\*(?!\*)|`([^`\n]+)`")
SUPERSCRIPT = str.maketrans("0123456789+-=()", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾")
SUBSCRIPT = str.maketrans("0123456789+-=()", "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎")
TEX_MACROS = {
    r"\alpha": "α", r"\beta": "β", r"\gamma": "γ", r"\delta": "δ", r"\epsilon": "ε",
    r"\varepsilon": "ε", r"\zeta": "ζ", r"\eta": "η", r"\theta": "θ", r"\vartheta": "ϑ",
    r"\iota": "ι", r"\kappa": "κ", r"\lambda": "λ", r"\mu": "μ", r"\nu": "ν",
    r"\xi": "ξ", r"\pi": "π", r"\rho": "ρ", r"\sigma": "σ", r"\tau": "τ",
    r"\phi": "φ", r"\varphi": "φ", r"\chi": "χ", r"\psi": "ψ", r"\omega": "ω",
    r"\Gamma": "Γ", r"\Delta": "Δ", r"\Theta": "Θ", r"\Lambda": "Λ", r"\Sigma": "Σ",
    r"\Phi": "Φ", r"\Psi": "Ψ", r"\Omega": "Ω",
    r"\nabla": "∇", r"\partial": "∂", r"\ell": "ℓ", r"\infty": "∞",
    r"\leq": "≤", r"\le": "≤", r"\geq": "≥", r"\ge": "≥", r"\neq": "≠", r"\ne": "≠",
    r"\approx": "≈", r"\equiv": "≡", r"\sim": "∼", r"\simeq": "≃", r"\propto": "∝",
    r"\in": "∈", r"\notin": "∉", r"\subset": "⊂", r"\subseteq": "⊆", r"\supset": "⊃", r"\supseteq": "⊇",
    r"\cup": "∪", r"\cap": "∩", r"\bigcup": "⋃", r"\bigcap": "⋂", r"\setminus": "∖",
    r"\emptyset": "∅", r"\varnothing": "∅", r"\forall": "∀", r"\exists": "∃",
    r"\wedge": "∧", r"\land": "∧", r"\vee": "∨", r"\lor": "∨", r"\bigwedge": "⋀", r"\bigvee": "⋁",
    r"\neg": "¬", r"\lnot": "¬", r"\mid": "|", r"\quad": " ", r"\qquad": "  ",
    r"\times": "×", r"\div": "÷", r"\cdot": "·", r"\pm": "±", r"\mp": "∓",
    r"\to": "→", r"\rightarrow": "→", r"\leftarrow": "←", r"\Rightarrow": "⇒", r"\implies": "⇒",
    r"\iff": "⇔", r"\leftrightarrow": "↔", r"\mapsto": "↦", r"\uparrow": "↑", r"\downarrow": "↓",
    r"\top": "⊤", r"\bot": "⊥", r"\perp": "⊥", r"\star": "⋆", r"\sum": "∑", r"\prod": "∏",
    r"\int": "∫", r"\ldots": "…", r"\cdots": "⋯", r"\dots": "…", r"\prime": "′",
    r"\|": "‖", r"\langle": "⟨", r"\rangle": "⟩", r"\mathbb": "", r"\mathcal": "", r"\mathscr": "",
    r"\mathfrak": "", r"\mathbf": "", r"\mathrm": "", r"\mathit": "", r"\mathsf": "",
    r"\bm": "", r"\boldsymbol": "", r"\text": "", r"\textbf": "", r"\textit": "",
    r"\operatorname": "", r"\left": "", r"\right": "", r"\big": "", r"\Big": "",
}
_MACRO_RE = re.compile(r"\\(?:[A-Za-z]+|\|)")
_ACCENT_RE = re.compile(r"\\(widehat|widetilde|overline|underline|tilde|hat|bar|vec|dot)\{([^{}]+)\}")
_FRAC_RE = re.compile(r"\\d?frac\{([^{}]+)\}\{([^{}]+)\}")
_SQRT_RE = re.compile(r"\\sqrt\{([^{}]+)\}")
_SCRIPT_RE = re.compile(r"([_^])(?:\{([^{}]*)\}|([A-Za-z0-9⋆⊤′+\-]))")


@lru_cache(maxsize=4)
def _resolve_font_path(configured: str | None) -> tuple[str, str]:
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
                    return css, str(path.parent)
        except (ValueError, RuntimeError):
            continue
    return "", ""


def _font_resources():
    css, parent = _resolve_font_path(os.environ.get("PAPER_DOC2X_CJK_FONT"))
    return (css, fitz.Archive(parent)) if css and parent else ("", None)


def _math_node(node):
    tag = node.tag.rsplit("}", 1)[-1]
    parts = [_math_node(child) for child in node]
    if tag in {"mi", "mn", "mo", "mtext"}:
        val = node.text or ""
        if tag == "mi" and (val.startswith("\\") or val in {"widehat", "widetilde", "operatorname", "mathcal", "mathbb", "mathscr", "bigwedge", "bigvee"}):
            raise ValueError("Unsupported TeX macro in MathML")
        return escape(val)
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


_FONT_WRAP_RE = re.compile(
    r"\\(?:mathcal|mathbb|mathscr|mathfrak|mathbf|mathrm|mathit|mathsf|mathtt|bm|boldsymbol|text|textbf|textit|operatorname)\{([^{}]+)\}"
)


def _tex_fallback_html(tex: str) -> str:
    expr = tex.strip()
    accent_marks = {
        "tilde": "\u0303", "widetilde": "\u0303",
        "hat": "\u0302", "widehat": "\u0302",
        "bar": "\u0304", "overline": "\u0304",
        "underline": "\u0332", "vec": "\u20d7", "dot": "\u0307",
    }
    # Unwrap font/accent macros cleanly from innermost braces outward so \widehat{\mathcal{M}}_t -> M̂_t.
    for _ in range(3):
        expr = _FONT_WRAP_RE.sub(r"\1", expr)
        expr = _ACCENT_RE.sub(lambda m: m[2] + accent_marks.get(m[1], ""), expr)
        expr = _FRAC_RE.sub(lambda m: f"({m[1]})/({m[2]})", expr)
        expr = _SQRT_RE.sub(lambda m: f"√({m[1]})", expr)
    expr = _MACRO_RE.sub(lambda m: TEX_MACROS.get(m[0], m[0].lstrip("\\")), expr)
    parts = []
    pos = 0
    for match in _SCRIPT_RE.finditer(expr):
        parts.append(escape(expr[pos:match.start()].replace("{", "").replace("}", "")))
        val = (match[2] if match[2] is not None else match[3] or "").replace("{", "").replace("}", "")
        if match[1] == "^" and re.fullmatch(r"[\d+\-=()]+", val):
            parts.append(escape(val.translate(SUPERSCRIPT)))
        elif match[1] == "_" and re.fullmatch(r"[\d+\-=()]+", val):
            parts.append(escape(val.translate(SUBSCRIPT)))
        elif val:
            tag = "sup" if match[1] == "^" else "sub"
            parts.append(f"<{tag}>{escape(val)}</{tag}>")
        pos = match.end()
    parts.append(escape(expr[pos:].replace("{", "").replace("}", "")))
    return "".join(parts)


def _inline_html(text):
    pieces = []
    position = 0
    for match in INLINE.finditer(text):
        pieces.append(escape(text[position:match.start()]))
        math_tex = match[1] if match[1] is not None else match[2]
        if math_tex is not None:
            formula = ""
            try:
                norm_tex = re.sub(r"\\widehat\b", r"\\hat", re.sub(r"\\widetilde\b", r"\\tilde", math_tex))
                norm_tex = re.sub(r"\\q?quad\b", " ", norm_tex)
                formula = _math_node(ET.fromstring(convert(norm_tex)))
            except Exception:
                formula = ""
            if not formula:
                formula = _tex_fallback_html(math_tex)
            pieces.append(f'<span class="math">{formula}</span>')
        elif match[3] is not None:
            pieces.append(f"<strong>{escape(match[3])}</strong>")
        elif match[4] is not None:
            pieces.append(f"<em>{escape(match[4])}</em>")
        else:
            pieces.append(f"<code>{escape(match[5])}</code>")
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


def _draw_page_overlay(layer, page, page_blocks, font_css, archive):
    bounds = page.rect
    entries = [(block, _block_bbox(block, bounds)) for block in page_blocks]
    spans = [
        span for block in page.get_text("dict", flags=fitz.TEXTFLAGS_TEXT)["blocks"]
        if block["type"] == 0 for line in block["lines"] for span in line["spans"]
        if span["text"].strip()
    ]
    static_boxes = [area for _, area in entries if not area.is_empty]
    placed_boxes: list[fitz.Rect] = []
    redactions: list[fitz.Rect] = []
    notes: list[tuple[fitz.Point, str]] = []

    # Coalesce overlapping consecutive same-column paragraph boxes (e.g. tall inline math splitting one paragraph).
    merged_entries: list[tuple[dict, fitz.Rect, str]] = []
    ordered = sorted(entries, key=lambda item: (item[1].y0, item[1].x0))
    for block, raw_box in ordered:
        kind = block["block_type"]
        if (raw_box.is_empty or kind not in REPLACEABLE or block.get("status") == "skipped"
                or not block.get("translated_md", "").strip()):
            continue
        text = translated(block)
        if kind in {"title", "heading"}:
            text = re.sub(r"^#{1,6}\s+", "", text)
        if not text:
            continue
        if merged_entries and kind == "paragraph" and merged_entries[-1][0]["block_type"] == "paragraph":
            prev_block, prev_box, prev_text = merged_entries[-1]
            x_ov = min(prev_box.x1, raw_box.x1) - max(prev_box.x0, raw_box.x0)
            y_ov = min(prev_box.y1, raw_box.y1) - max(prev_box.y0, raw_box.y0)
            if x_ov > min(prev_box.width, raw_box.width) * 0.45 and y_ov > 2.0:
                merged_entries[-1] = (prev_block, prev_box | raw_box, prev_text + text)
                continue
        merged_entries.append((block, raw_box, text))

    for block, raw_box, text in merged_entries:
        kind = block["block_type"]

        # Avoid vertical collision with already-placed translated boxes in the same column band.
        box = fitz.Rect(raw_box)
        for prev in placed_boxes:
            x_overlap = min(prev.x1, box.x1) - max(prev.x0, box.x0)
            if x_overlap > min(prev.width, box.width) * 0.25 and prev.y0 < box.y1 and prev.y1 > box.y0:
                if prev.y1 + 1.5 < box.y1 - 6:
                    box.y0 = max(box.y0, prev.y1 + 1.5)

        markup = _inline_html(text)
        size = _size_for(raw_box, spans, kind)
        centered = kind == "title" and abs((box.x0 + box.x1 - bounds.width) / 2) < 14
        css = _block_css(font_css, size, kind, centered)
        fallback = _block_css("", size, kind, centered) if font_css else css
        expanded = _spare_space(box, static_boxes + placed_boxes, bounds)
        unplaced = True
        attempts = [(box, 0.68)]
        if expanded != box:
            attempts.append((expanded, 0.62))
        attempts.append((expanded, 0.44))
        for target, scale in attempts:
            try:
                spare, _ = layer.insert_htmlbox(target, markup, css=css, archive=archive, scale_low=scale)
            except (ValueError, RuntimeError):
                try:
                    spare, _ = layer.insert_htmlbox(target, markup, css=fallback, scale_low=scale)
                except (ValueError, RuntimeError):
                    continue
            if spare >= 0:
                redactions.append(raw_box | target)
                placed_boxes.append(target)
                unplaced = False
                break
        if unplaced:
            notes.append((raw_box.tl, text))
    return redactions, notes


def _place_overlay(page, page_blocks, font_css, archive, *, scanned=False):
    bounds = page.rect
    with fitz.open() as overlay:
        layer = overlay.new_page(width=bounds.width, height=bounds.height)
        redactions, notes = _draw_page_overlay(layer, page, page_blocks, font_css, archive)
        if redactions:
            # Font buffers created by insert_htmlbox are large until subsetted.
            # Compile one page at a time so multi-page papers stay bounded in RAM.
            overlay.subset_fonts()
            data = overlay.tobytes(garbage=1, deflate=True, deflate_fonts=True)
            for box in redactions:
                page.add_redact_annot(box, fill=(1, 1, 1) if scanned else False, cross_out=False)
            page.apply_redactions(
                images=fitz.PDF_REDACT_IMAGE_NONE,
                graphics=fitz.PDF_REDACT_LINE_ART_NONE,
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
                scanned = len(page.get_text().strip()) < 20 and bool(page.get_images())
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
