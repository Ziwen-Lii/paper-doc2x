from dataclasses import dataclass
import re

import pymupdf as fitz

MATH_FONT = re.compile(
    r"CMMI|CMSY|CMEX|MSAM|MSBM|MTMI|CambriaMath|LatinModernMath|"
    r"STIX(?:TwoMath|Math|Size|Integrals|General-Regular)?$",
    re.I,
)
MATH_SYMBOL = re.compile(r"[=<>±×÷∓⋅∗∞≤≥≈≠∈∉∪∩∑∏√∫→α-ωΑ-Ω]")
EQUATION_NUMBER = re.compile(r"\(\d+(?:\.\d+)*[a-z]?\)\s*$", re.I)
CITATION = re.compile(
    r"\[\s*\d+[a-z]?(?:\s*[,;–—-]\s*\d+[a-z]?)*\s*\]"
    r"|\((?=[^()\n]{0,160}\))"
    r"[A-ZÀ-ÖØ-Þ][^()\n\d]*?(?:,\s*|et al\.\s+)(?:19|20)\d{2}[a-z]?"
    r"(?:[^()\n]*?)\)"
)
EXPLICIT = re.compile(r"\$(?!\$)[^$\n]+\$|\\\([^\n]+?\\\)")
ATOM = (
    r"(?:[a-zA-Zα-ωΑ-Ω]\d?|\d+(?:\.\d+)?|\\[a-zA-Z]+)"
    r"(?:[\^_](?:\{[^{}\n]+\}|[a-zA-Z0-9])|[²³¹⁰⁴⁵⁶⁷⁸⁹₀-₉]+)*"
)
EQUATION = re.compile(
    rf"(?<![\w\\]){ATOM}(?:\s*[=<>±×÷∓⋅∗≤≥≈≠∈∉→+−*/-]\s*{ATOM})+(?!\w)"
)
TEX_FRAGMENT = re.compile(
    r"(?<![\w\\])(?:[a-zA-Zα-ωΑ-Ω]\d?(?:[\^_](?:\{[^{}\n]+\}|[a-zA-Z0-9])"
    r"|[²³¹⁰⁴⁵⁶⁷⁸⁹₀-₉]+)+|"
    r"\\(?:frac|sqrt|alpha|beta|gamma|lambda|theta|mu|sigma)(?:\{[^{}\n]*\})*)(?!\w)"
)
NUMERIC_RANGE = re.compile(r"[\d.]+(?:\s*[-−]\s*[\d.]+)+\Z")
PROSE_PHRASE = re.compile(r"\b[A-Za-z]{2,}(?:[ -]+[A-Za-z]{2,}){2}\b")
MATH_OPERATOR = re.compile(r"[=<>±×÷∓⋅∗∞≤≥≈≠∈∉∪∩∑∏√∫→∼−]")
UNICODE_OPERATORS = {
    "≤": r"\leq", "≥": r"\geq", "≠": r"\neq", "≈": r"\approx",
    "×": r"\times", "÷": r"\div", "⋅": r"\cdot", "±": r"\pm",
    "∓": r"\mp", "∞": r"\infty", "∈": r"\in", "∫": r"\int",
    "∑": r"\sum", "∏": r"\prod", "→": r"\to", "−": "-",
    "α": r"\alpha", "β": r"\beta", "γ": r"\gamma", "δ": r"\delta",
    "θ": r"\theta", "λ": r"\lambda", "μ": r"\mu", "σ": r"\sigma",
    "φ": r"\phi", "ψ": r"\psi", "ω": r"\omega", "π": r"\pi",
}
SUPERSCRIPTS = "⁰¹²³⁴⁵⁶⁷⁸⁹"
SUBSCRIPTS = "₀₁₂₃₄₅₆₇₈₉"


@dataclass(frozen=True)
class Fragment:
    start: int
    end: int
    scripts: tuple[tuple[int, int, str], ...] = ()


@dataclass
class NativeText:
    item: dict
    box: fitz.Rect
    text: str
    fragments: list[Fragment]
    math_chars: int

    @property
    def prose(self):
        return bool(PROSE_PHRASE.search(self.baseline_text))

    @property
    def baseline_text(self):
        parts = []
        start = 0
        for fragment in self.fragments:
            if fragment.scripts:
                parts.append(self.text[start:fragment.start])
                start = fragment.end
        parts.append(self.text[start:])
        return "".join(parts)


def _math_font(span):
    font = span["font"]
    text = span["text"].strip()
    if font.upper().startswith("STIX") and not re.search(r"math|size|integral", font, re.I):
        return bool(MATH_SYMBOL.search(text) or len(text) <= 3)
    return bool(MATH_FONT.search(font))


def _baseline_script(span, baseline):
    offset = span["origin"][1] - baseline["origin"][1]
    if span["flags"] & fitz.TEXT_FONT_SUPERSCRIPT:
        return "^"
    if span["size"] >= baseline["size"] * 0.90 or abs(offset) < 1:
        return ""
    return "^" if offset < 0 else "_"


def extract_text(lines):
    """Return readable text, ranges of font/baseline math and display-math weight."""
    parts = []
    length = 0
    fragments = []
    math_chars = 0
    for line in lines:
        spans = [s for s in line["spans"] if s["text"]]
        if not spans:
            continue
        baseline = max(spans, key=lambda s: s["size"])
        if parts and not parts[-1][-1:].isspace() and not spans[0]["text"][0].isspace():
            parts.append(" ")
            length += 1
        previous = None
        for span in spans:
            text = span["text"]
            script = _baseline_script(span, baseline)
            gap = span["bbox"][0] - previous["bbox"][2] if previous else 0
            if (previous and gap > max(1.2, span["size"] * 0.16) and not script
                    and not previous["text"][-1].isspace() and not text[0].isspace()):
                parts.append(" ")
                length += 1
            if text.strip() and (_math_font(span) or script):
                left = length + len(text) - len(text.lstrip())
                right = length + len(text.rstrip())
                scripts = ((left, right, script),) if script else ()
                fragments.append(Fragment(left, right, scripts))
                math_chars += len(text.strip())
            parts.append(text)
            length += len(text)
            previous = span

    raw = "".join(parts)
    first = len(raw) - len(raw.lstrip())
    fragments = [
        Fragment(
            item.start - first,
            item.end - first,
            tuple((start - first, end - first, mark) for start, end, mark in item.scripts),
        )
        for item in fragments
    ]
    return raw.strip(), fragments, math_chars


def to_latex(text):
    for digits, operator in ((SUPERSCRIPTS, "^"), (SUBSCRIPTS, "_")):
        mapping = str.maketrans(digits, "0123456789")
        text = re.sub(f"[{digits}]+", lambda m: operator + "{" + m[0].translate(mapping) + "}", text)
    return "".join(
        UNICODE_OPERATORS[c] + (" " if c != "−" else "") if c in UNICODE_OPERATORS else c
        for c in text
    ).strip()


def _math_markdown(text, fragment):
    raw = text[fragment.start:fragment.end]
    if raw.startswith("$") and raw.endswith("$"):
        return raw
    if raw.startswith(r"\(") and raw.endswith(r"\)"):
        return "$" + raw[2:-2] + "$"
    if fragment.scripts:
        parts = []
        previous = fragment.start
        for start, end, mark in fragment.scripts:
            parts.extend((to_latex(text[previous:start]), mark, "{", to_latex(text[start:end]), "}"))
            previous = end
        parts.append(to_latex(text[previous:fragment.end]))
        return "$" + "".join(parts) + "$"
    return "$" + to_latex(raw) + "$"


def _annotated_scripts(text, fragments):
    linked = []
    for item in fragments:
        if not item.scripts:
            continue
        if linked and linked[-1].end == item.start:
            previous = linked[-1]
            linked[-1] = Fragment(previous.start, item.end, previous.scripts + item.scripts)
            continue
        start = item.start
        if start and re.search(r"(?<!\w)[a-zA-Zα-ωΑ-Ω]$", text[:start]):
            start -= 1
        linked.append(Fragment(start, item.end, item.scripts))
    return linked


def protect_inline(text, font_fragments):
    selected = []

    def add(kind, start, end, scripts=()):
        if not any(start < latter.end and end > latter.start for _, latter in selected):
            selected.append((kind, Fragment(start, end, scripts)))

    for match in CITATION.finditer(text):
        add("CITE", *match.span())
    for match in EXPLICIT.finditer(text):
        add("MATH", *match.span())
    for item in _annotated_scripts(text, font_fragments):
        add("MATH", item.start, item.end, item.scripts)
    for expression in (EQUATION, TEX_FRAGMENT):
        for match in expression.finditer(text):
            if not NUMERIC_RANGE.fullmatch(match[0]):
                add("MATH", *match.span())
    for item in font_fragments:
        if not item.scripts:
            add("MATH", item.start, item.end)

    chunks = []
    pos = 0
    substitutions = {}
    counts = {"MATH": 0, "CITE": 0}
    for kind, item in sorted(selected, key=lambda entry: entry[1].start):
        token = f"[[{kind}_{counts[kind]}]]"
        counts[kind] += 1
        chunks.extend((text[pos:item.start], token))
        substitutions[token] = (
            text[item.start:item.end] if kind == "CITE" else _math_markdown(text, item)
        )
        pos = item.end
    chunks.append(text[pos:])
    return "".join(chunks), substitutions


def is_display_math(text, math_chars, bbox, width):
    x0, _, x1, _ = bbox
    centered = abs((x0 + x1) / 2 - width / 2) <= width * 0.115
    numbered = EQUATION_NUMBER.search(text)
    if not PROSE_PHRASE.search(text) and centered and numbered and (
        MATH_SYMBOL.search(text[:numbered.start()]) or TEX_FRAGMENT.search(text)
    ):
        return True
    return (
        not PROSE_PHRASE.search(text) and math_chars >= 2
        and math_chars / max(1, len(text)) >= 0.53
    )


def _distance(a, b):
    return max(0, a.x0 - b.x1, b.x0 - a.x1), max(0, a.y0 - b.y1, b.y0 - a.y1)


def _touches_prose(box, baselines, body_size):
    for line in baselines:
        x_gap, _ = _distance(box, line)
        y_overlap = min(box.y1, line.y1) - max(box.y0, line.y0)
        if x_gap <= body_size and y_overlap >= min(box.height, line.height) * 0.45:
            return True
    return False


def _looks_centered(box, bounds, prose):
    # Match a nearby prose column when present, including either side of a two-column page.
    near = [
        line for line in prose
        if line.width >= bounds.width * 0.20 and _distance(box, line)[1] <= 135
    ]
    x = (box.x0 + box.x1) / 2
    return (
        abs(x - bounds.width / 2) <= bounds.width * 0.16
        or any(abs(x - (line.x0 + line.x1) / 2) <= line.width * 0.23 for line in near)
    )


def display_regions(blocks, bounds, body_size):
    """Group TeX fragments before deciding which regions are display equations."""
    prose_lines = [
        fitz.Rect(line["bbox"]) for block in blocks if block.prose for line in block.item["lines"]
    ]
    pending = [
        block for block in blocks
        if not block.prose and block.box.height < body_size * 5
        and (
            block.math_chars
            or MATH_OPERATOR.search(block.baseline_text)
            or EQUATION_NUMBER.fullmatch(block.text)
        )
    ]
    result = []
    while pending:
        first = pending.pop(0)
        region = fitz.Rect(first.box)
        group = [first]

        # Run until the bounds stop growing so scripts and fraction pieces are retained.
        while True:
            nearby = []
            distant = []
            for block in pending:
                x_gap, y_gap = _distance(region, block.box)
                if x_gap <= body_size * 1.7 and y_gap <= body_size * 0.15:
                    nearby.append(block)
                else:
                    distant.append(block)
            if not nearby:
                break
            for block in nearby:
                region |= block.box
            group.extend(nearby)
            pending = distant

        if _touches_prose(region, prose_lines, body_size) or not _looks_centered(region, bounds, prose_lines):
            continue
        content = " ".join(block.text for block in sorted(group, key=lambda b: (b.box.x0, b.box.y0)))
        weight = sum(block.math_chars for block in group)
        baseline_weight = sum(
            fragment.end - fragment.start for block in group
            for fragment in block.fragments if not fragment.scripts
        )
        operator = any(MATH_OPERATOR.search(block.baseline_text) for block in group)
        if region.width < body_size * 1.4 and not EQUATION_NUMBER.search(content):
            continue
        if is_display_math(content, baseline_weight, region, bounds.width) or (
            operator and (weight >= 2 or EQUATION_NUMBER.search(content))
        ):
            result.append((region, group, content))
    return result


def display_markdown(text):
    number = EQUATION_NUMBER.search(text)
    expression = text[:number.start()].rstrip() if number else text
    if expression.startswith("$$") and expression.endswith("$$"):
        return expression
    if expression.startswith("$") and expression.endswith("$"):
        expression = expression[1:-1]
    return "$$" + to_latex(expression) + "$$"
