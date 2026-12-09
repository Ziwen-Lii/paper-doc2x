from dataclasses import dataclass
import re
from statistics import median

import pymupdf as fitz

SUBSET_PREFIX = re.compile(r"^[A-Z]{6}\+")
MATH_FONT = re.compile(
    r"CMMI|CMSY|CMEX|MSAM|MSBM|MTMI|CambriaMath|LatinModernMath|"
    r"STIX(?:Two)?Math|STIXSize|STIXIntegrals",
    re.I,
)
CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
MATH_SYMBOL = re.compile(r"[=<>±×÷∓⋅∗∞≤≥≈≠∈∉∪∩∑∏√∫→α-ωΑ-Ω∇∂ℓ∥∆Δ]")
TRAILING_OPERAND = re.compile(r"^\s*(?:-?\d+(?:\.\d+)?|[A-Za-zα-ωΑ-Ω])(?=$|[\s,.;:)\]}])")
EQUATION_NUMBER = re.compile(r"\((?:[A-Z]\.?\d+|\d+(?:\.\d+)*)[a-z]?\)\s*$", re.I)
CITATION = re.compile(
    r"\[\s*\d+[a-z]?(?:\s*[,;–—-]\s*\d+[a-z]?)*\s*\]"
    r"|\((?=[^()\n]{0,160}\))"
    r"[A-ZÀ-ÖØ-Þ][^()\n\d]*?(?:,\s*|et al\.\s+)(?:19|20)\d{2}[a-z]?"
    r"(?:[^()\n]*?)\)"
)
EXPLICIT = re.compile(r"(?<!\\)\$(?!\$)(?!\s)[^$\n]+?(?<!\s)\$|\\\([^\n]+?\\\)")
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
NUMERIC_RANGE = re.compile(r"[\d.]+(?:\s*[-−/]\s*[\d.]+)+\Z")
NON_MATH_COMPOUND = re.compile(
    r"^(?:\d+-[A-Za-z]|[A-Za-z]-\d+|[A-Za-z]/[A-Za-z]|-?\d+(?:\.\d+)?(?:,\s*-?\d+(?:\.\d+)?)*)\Z"
)
CURRENCY_PROSE = re.compile(r"^\$\d[\d,.]*(?:[kKmMbB])?\s+.*[A-Za-z]{2,}\s+.*[A-Za-z]{2,}")
PROSE_PHRASE = re.compile(r"\b[A-Za-z]{2,}(?:[ -]+[A-Za-z]{2,}){2}\b")
MATH_OPERATOR = re.compile(r"[=<>±×÷∓⋅∗∞≤≥≈≠∈∉∪∩∑∏√∫→∼−∇∂∥]")
MATH_BRIDGE = re.compile(r"^[\s=<>±×÷∓⋅∗∞≤≥≈≠∈∉∪∩→∼−+*/()\[\]{},|′·0-9-]{1,24}$")
PROSE_WORD = re.compile(r"[A-Za-z]{2,}")
KEEP_HYPHEN_PREFIX = {
    "non", "self", "cross", "multi", "semi", "well", "high", "low", "two", "one",
    "three", "four", "end", "long", "short", "real", "fine", "zero", "few", "sub",
    "meta", "auto", "inter", "intra", "co", "counter", "over", "under", "out", "in",
    "time", "task", "model", "token", "layer", "block", "source", "target", "single",
    "double", "open", "closed", "half", "full", "step", "state", "data", "word",
    "char", "line", "page", "part", "post", "pre", "anti", "pseudo", "quasi", "ultra",
}
UNICODE_OPERATORS = {
    "≤": r"\leq", "≥": r"\geq", "≠": r"\neq", "≈": r"\approx",
    "×": r"\times", "÷": r"\div", "⋅": r"\cdot", "±": r"\pm",
    "∓": r"\mp", "∞": r"\infty", "∈": r"\in", "∉": r"\notin",
    "∪": r"\cup", "∩": r"\cap", "∫": r"\int", "∑": r"\sum",
    "∏": r"\prod", "√": r"\sqrt", "→": r"\to", "−": "-",
    "∼": r"\sim", "∇": r"\nabla", "∂": r"\partial", "ℓ": r"\ell",
    "∥": r"\|", "∆": r"\Delta", "Δ": r"\Delta", "′": "'", "⊤": r"\top",
    "α": r"\alpha", "β": r"\beta", "γ": r"\gamma", "δ": r"\delta",
    "ε": r"\epsilon", "η": r"\eta", "θ": r"\theta", "λ": r"\lambda",
    "μ": r"\mu", "ν": r"\nu", "ξ": r"\xi", "ρ": r"\rho",
    "σ": r"\sigma", "τ": r"\tau", "φ": r"\phi", "ψ": r"\psi",
    "ω": r"\omega", "π": r"\pi", "Γ": r"\Gamma", "Θ": r"\Theta",
    "Λ": r"\Lambda", "Ξ": r"\Xi", "Π": r"\Pi", "Σ": r"\Sigma",
    "Φ": r"\Phi", "Ψ": r"\Psi", "Ω": r"\Omega",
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
    font = SUBSET_PREFIX.sub("", span["font"])
    text = span["text"].strip()
    if font.upper().startswith("STIX") and not re.search(r"math|size|integral", font, re.I):
        return bool(MATH_SYMBOL.search(text) or (len(text) <= 2 and text.isalpha() and len(text) == 1))
    return bool(MATH_FONT.search(font))


def _line_baseline(spans):
    """Select the dominant prose baseline span on a line (resistant to tall ∑/∫ glyphs)."""
    prose_spans = [
        s for s in spans
        if s["text"].strip() and not _math_font(s) and not (s["flags"] & fitz.TEXT_FONT_SUPERSCRIPT)
    ]
    pool = prose_spans or [s for s in spans if s["text"].strip()] or spans
    # Weighted median by character count prevents a single tall symbol from becoming the baseline.
    weighted_sizes = []
    for s in pool:
        weight = max(1, min(20, len(s["text"].strip())))
        weighted_sizes.extend([s["size"]] * weight)
    target_size = median(weighted_sizes) if weighted_sizes else max(s["size"] for s in pool)
    return min(pool, key=lambda s: (abs(s["size"] - target_size), -len(s["text"].strip())))


def _baseline_script(span, baseline):
    text = span["text"].strip()
    if not text:
        return ""
    smaller = span["size"] < baseline["size"] * 0.88
    if not smaller:
        return ""
    # Reject normal multi-word prose spans or multi-letter prose words slightly smaller than baseline.
    if PROSE_PHRASE.search(text) or (" " in text and sum(c.isalpha() for c in text) >= 6):
        return ""
    if len(text) >= 3 and text.isalpha() and not _math_font(span) and span["size"] >= baseline["size"] * 0.78:
        return ""
    offset = span["origin"][1] - baseline["origin"][1]
    if span["flags"] & fitz.TEXT_FONT_SUPERSCRIPT:
        return "^"
    if abs(offset) < max(0.8, baseline["size"] * 0.08):
        return ""
    return "^" if offset < 0 else "_"


def _should_strip_wrap_hyphen(prev_tail: str, next_text: str) -> bool:
    if len(prev_tail) < 2 or prev_tail[-1] != "-" or not prev_tail[-2].isalpha():
        return False
    if not next_text or not next_text[0].islower():
        return False
    # Preserve real hyphenated compound words like "self-evolution", "non-stationary", "long-term".
    word_match = re.search(r"([A-Za-z]+)-$", prev_tail)
    if word_match and word_match.group(1).casefold() in KEEP_HYPHEN_PREFIX:
        return False
    return True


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
        cleaned_first = ""
        for sp in spans:
            c = CONTROL_CHARS.sub("", sp["text"])
            if c:
                cleaned_first = c
                break
        if not cleaned_first:
            continue
        baseline = _line_baseline(spans)
        prev_tail = parts[-1] if parts else ""
        hyphen_wrap = (
            len(prev_tail) >= 2
            and prev_tail[-1] == "-"
            and prev_tail[-2].isalpha()
            and cleaned_first[0].islower()
        )
        if hyphen_wrap and _should_strip_wrap_hyphen(prev_tail, cleaned_first):
            parts[-1] = prev_tail[:-1]
            length -= 1
            if fragments and fragments[-1].end > length:
                last = fragments[-1]
                new_end = min(last.end, length)
                if new_end > last.start:
                    fragments[-1] = Fragment(
                        last.start, new_end,
                        tuple((a, min(b, new_end), m) for a, b, m in last.scripts if a < new_end),
                    )
                else:
                    fragments.pop()
        elif parts and not prev_tail[-1:].isspace() and not cleaned_first[0].isspace() and not hyphen_wrap:
            parts.append(" ")
            length += 1
        previous = None
        for span in spans:
            text = CONTROL_CHARS.sub("", span["text"])
            if not text:
                continue
            script = _baseline_script(span, baseline)
            gap = span["bbox"][0] - previous["bbox"][2] if previous else 0
            if (previous and gap > max(1.2, span["size"] * 0.16) and not script
                    and not CONTROL_CHARS.sub("", previous["text"])[-1:].isspace() and not text[0].isspace()):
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
        if item.end > first
    ]
    return raw.strip(), fragments, math_chars


def to_latex(text):
    for digits, operator in ((SUPERSCRIPTS, "^"), (SUBSCRIPTS, "_")):
        mapping = str.maketrans(digits, "0123456789")
        text = re.sub(f"[{digits}]+", lambda m: operator + "{" + m[0].translate(mapping) + "}", text)
    out = "".join(
        UNICODE_OPERATORS[c] + (" " if c not in {"−", "′"} else "") if c in UNICODE_OPERATORS else c
        for c in text
    )
    return " ".join(out.split())


def _coalesce_scripts(text: str, scripts: tuple[tuple[int, int, str], ...]) -> list[tuple[int, int, str]]:
    """Merge consecutive script spans with the same operator (^ or _) to avoid invalid double scripts."""
    if not scripts:
        return []
    ordered = sorted(scripts)
    merged: list[list] = [[ordered[0][0], ordered[0][1], ordered[0][2]]]
    for start, end, mark in ordered[1:]:
        prev_start, prev_end, prev_mark = merged[-1]
        if start < prev_end:
            if mark == prev_mark:
                merged[-1][1] = max(prev_end, end)
            continue
        gap = text[prev_end:start]
        if mark == prev_mark and (not gap or gap.isspace() or gap in {",", ":", "-", "+", "(", ")"}):
            merged[-1][1] = max(prev_end, end)
        else:
            merged.append([start, end, mark])
    return [(s, e, m) for s, e, m in merged if e > s]


def _math_markdown(text, fragment):
    raw = text[fragment.start:fragment.end].strip()
    if raw.startswith("$") and raw.endswith("$") and raw.count("$") == 2:
        return raw
    if raw.startswith(r"\(") and raw.endswith(r"\)"):
        return "$" + raw[2:-2] + "$"
    if fragment.scripts:
        parts = []
        previous = fragment.start
        for start, end, mark in _coalesce_scripts(text, fragment.scripts):
            if start < previous:
                continue
            prefix = to_latex(text[previous:start])
            if prefix:
                parts.append(prefix)
            inner = to_latex(text[start:end])
            if inner:
                # Guard against double superscript/subscript if prefix itself ended with same mark.
                if parts and parts[-1].endswith("}") and len(parts) >= 3 and parts[-3] == mark:
                    parts[-2] = parts[-2] + inner
                else:
                    parts.extend((mark, "{", inner, "}"))
            previous = end
        tail = to_latex(text[previous:fragment.end])
        if tail:
            parts.append(tail)
        expr = "".join(parts).replace("$", "").strip()
        return ("$" + expr + "$") if expr else raw
    expr = to_latex(raw).replace("$", "").strip()
    return ("$" + expr + "$") if expr else raw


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
        if start and re.search(r"(?<!\w)[a-zA-Zα-ωΑ-Ω∆Δ∇∂ℓ]$", text[:start]):
            start -= 1
        linked.append(Fragment(start, item.end, item.scripts))
    return linked


def _merge_math_fragments(text, items):
    """Coalesce adjacent math fragments separated only by math connectors or spaces."""
    if not items:
        return []
    ordered = sorted(items, key=lambda pair: pair[1].start)
    merged = [ordered[0]]
    for kind, item in ordered[1:]:
        prev_kind, prev = merged[-1]
        if kind == "MATH" and prev_kind == "MATH":
            gap = text[prev.end:item.start]
            if item.start <= prev.end or (MATH_BRIDGE.fullmatch(gap) and not PROSE_WORD.search(gap)):
                # Never bridge across sentence punctuation.
                if not (gap.isspace() and text[max(0, prev.end - 1):prev.end] in ".;:!?"):
                    prev_raw = text[prev.start:prev.end]
                    next_raw = text[item.start:item.end]
                    if not (prev_raw.startswith("$") or next_raw.startswith("$")
                            or prev_raw.startswith(r"\(") or next_raw.startswith(r"\(")):
                        combined_scripts = tuple(sorted(set(prev.scripts + item.scripts)))
                        merged[-1] = ("MATH", Fragment(prev.start, max(prev.end, item.end), combined_scripts))
                        continue
        merged.append((kind, item))
    return merged


def _expand_brackets(text, kind, item):
    """Include tight enclosing braces/parens or math prefixes immediately attached to a math span."""
    if kind != "MATH":
        return item
    raw = text[item.start:item.end]
    if raw.startswith("$") or raw.startswith(r"\("):
        return item
    start, end = item.start, item.end
    while start > 0 and text[start - 1] in "{([" and not (start > 1 and text[start - 2].isalnum()):
        opener = text[start - 1]
        closer = {"{": "}", "(": ")", "[": "]"}[opener]
        if end < len(text) and text[end] == closer:
            start -= 1
            end += 1
        elif text[start:end].count(closer) > text[start:end].count(opener):
            start -= 1
        else:
            break
    while end < len(text) and text[end] in "})]":
        ch = text[end]
        opener = {"}": "{", ")": "(", "]": "["}[ch]
        if text[start:end].count(opener) > text[start:end].count(ch):
            end += 1
        else:
            break
    return Fragment(start, end, item.scripts)


def _is_trivial_non_math(raw: str) -> bool:
    stripped = raw.strip()
    if not stripped:
        return True
    if stripped in {".", ",", ";", ":", "-", "–", "—", "(", ")", "[", "]", "{", "}"}:
        return True
    if NON_MATH_COMPOUND.fullmatch(stripped):
        return True
    return False


def protect_inline(text, font_fragments):
    selected = []

    def add(kind, start, end, scripts=()):
        if start >= end:
            return
        overlapping = [idx for idx, (_, latter) in enumerate(selected) if start < latter.end and end > latter.start]
        if not overlapping:
            selected.append((kind, Fragment(start, end, scripts)))
        elif scripts and kind == "MATH":
            for idx in overlapping:
                ek, ef = selected[idx]
                if ek == "MATH" and not ef.scripts and ef.start <= start and end <= ef.end:
                    selected[idx] = (ek, Fragment(ef.start, ef.end, tuple(sorted(set(ef.scripts + scripts)))))

    # Protect explicit $...$ / \(...\) math BEFORE citations so $x \in [0, 1]$ isn't broken by [0, 1].
    for match in EXPLICIT.finditer(text):
        if not CURRENCY_PROSE.match(match[0]):
            add("MATH", *match.span())
    for match in CITATION.finditer(text):
        add("CITE", *match.span())
    for item in _annotated_scripts(text, font_fragments):
        add("MATH", item.start, item.end, item.scripts)
    for item in font_fragments:
        add("MATH", item.start, item.end, item.scripts)
    for expression in (EQUATION, TEX_FRAGMENT):
        for match in expression.finditer(text):
            if not NUMERIC_RANGE.fullmatch(match[0]) and not NON_MATH_COMPOUND.fullmatch(match[0]):
                add("MATH", *match.span())

    coalesced = _merge_math_fragments(text, selected)
    normalized = []
    for kind, item in coalesced:
        item = _expand_brackets(text, kind, item)
        if kind == "MATH":
            s, e = item.start, item.end
            raw = text[s:e]
            if not (raw.startswith("$") or raw.startswith(r"\(")):
                while e > s + 1 and text[e - 1] in ".,;:!?" and not text[s:e].endswith("..."):
                    e -= 1
                if e > s and text[e - 1] in "=<>≤≥≈≠∈∉+-*/∼":
                    if tail := TRAILING_OPERAND.match(text[e:]):
                        e += tail.end()
                if _is_trivial_non_math(text[s:e]) and not item.scripts:
                    continue
                trimmed_scripts = tuple((a, min(b, e), m) for a, b, m in item.scripts if a < e)
                item = Fragment(s, e, trimmed_scripts)
        normalized.append((kind, item))

    normalized = _merge_math_fragments(text, normalized)

    chunks = []
    pos = 0
    substitutions = {}
    counts = {"MATH": 0, "CITE": 0}
    for kind, item in sorted(normalized, key=lambda entry: entry[1].start):
        if item.start < pos:
            continue
        rendered = text[item.start:item.end] if kind == "CITE" else _math_markdown(text, item)
        if kind == "MATH" and not rendered.strip("$ "):
            continue
        token = f"[[{kind}_{counts[kind]}]]"
        counts[kind] += 1
        chunks.extend((text[pos:item.start], token))
        substitutions[token] = rendered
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
        if not block.prose and block.box.height < body_size * 12
        and (
            block.math_chars
            or MATH_OPERATOR.search(block.baseline_text)
            or EQUATION_NUMBER.fullmatch(block.text)
        )
    ]
    # Process equation bodies before standalone equation numbers so "(1)" attaches to its equation.
    pending.sort(key=lambda b: (1 if EQUATION_NUMBER.fullmatch(b.text.strip()) else 0, b.box.y0, b.box.x0))
    result = []
    while pending:
        first = pending.pop(0)
        region = fitz.Rect(first.box)
        group = [first]

        while True:
            nearby = []
            distant = []
            for block in pending:
                x_gap, y_gap = _distance(region, block.box)
                is_eq_num = bool(EQUATION_NUMBER.fullmatch(block.text.strip()))
                same_row_eq_num = (
                    is_eq_num
                    and block.box.x0 >= region.x0
                    and x_gap <= bounds.width * 0.45
                    and y_gap <= body_size * 0.65
                )
                stacked_math = (
                    not is_eq_num
                    and x_gap <= body_size * 1.7
                    and y_gap <= body_size * 0.50
                )
                if same_row_eq_num or stacked_math:
                    candidate = region | block.box
                    if not _touches_prose(candidate, prose_lines, body_size):
                        nearby.append(block)
                        continue
                distant.append(block)
            if not nearby:
                break
            for block in nearby:
                region |= block.box
            group.extend(nearby)
            pending = distant

        if _touches_prose(region, prose_lines, body_size) or not _looks_centered(region, bounds, prose_lines):
            continue
        if all(EQUATION_NUMBER.fullmatch(block.text.strip()) for block in group):
            continue
        content = " ".join(
            block.text for block in sorted(
                group,
                key=lambda b: (round(b.box.y0 / max(4.0, body_size * 0.55)), b.box.x0),
            )
        )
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
