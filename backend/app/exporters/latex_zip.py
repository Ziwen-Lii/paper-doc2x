"""Reflow the page-block IR into a safe, selectable bilingual paper."""

from dataclasses import dataclass, field
from html import escape
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unicodedata
from zipfile import ZIP_DEFLATED, ZipFile

from latex2mathml.converter import convert
import pymupdf as fitz

from .common import TOKEN, ExportSource, asset, original, translated
from .tabular import rows_from_block, split_table_markdown, translated_rows
from ..parser.math_guard import EQUATION_NUMBER, UNICODE_OPERATORS, to_latex


_TEX = r"""
\documentclass[a4paper,10pt]{article}
\usepackage[margin=25mm,footskip=13mm]{geometry}
\usepackage{fontspec}
\usepackage{xeCJK}
\usepackage{amsmath,amssymb}
\DeclareMathOperator*{\argmax}{arg\,max}
\DeclareMathOperator*{\argmin}{arg\,min}
\usepackage{graphicx,booktabs,tabularx}
\usepackage{tcolorbox}
\tcbuselibrary{breakable}
\IfFontExistsTF{STIX Two Text}{\setmainfont{STIX Two Text}}{\setmainfont{texgyretermes-regular.otf}[BoldFont=texgyretermes-bold.otf]}
\IfFontExistsTF{texgyretermes-regular.otf}{\newfontfamily\paperheading{texgyretermes-regular.otf}[BoldFont=texgyretermes-bold.otf]}{\newcommand{\paperheading}{\rmfamily}}
\IfFontExistsTF{Noto Serif CJK SC}{\setCJKmainfont{Noto Serif CJK SC}}{%
  \IfFontExistsTF{Songti SC}{\setCJKmainfont{Songti SC}}{\setCJKmainfont{FandolSong-Regular.otf}[BoldFont=FandolSong-Bold.otf]}}
\setlength{\parindent}{1.7em}
\setlength{\parskip}{0pt}
\linespread{1.14}
\emergencystretch=2em
\raggedbottom
\pagestyle{plain}
\newtcolorbox{translation}{breakable, colback=black!6, colframe=black!24,
  boxrule=.35pt, arc=1.5pt, boxsep=0pt, left=8pt, right=8pt, top=5pt, bottom=5pt,
  before skip=4pt, after skip=6pt, pad at break*=3pt}
\newcommand{\reserveheading}{\par
  \ifdim\pagegoal<\maxdimen
    \dimen0=\pagegoal \advance\dimen0 by -\pagetotal
    \ifdim\dimen0<68pt \newpage\fi
  \fi}
\newsavebox{\captionedmediabox}
\newcommand{\captionedmedia}[1]{\par
  \sbox{\captionedmediabox}{\begin{minipage}{\linewidth}#1\end{minipage}}%
  \ifdim\dimexpr\ht\captionedmediabox+\dp\captionedmediabox\relax<\textheight
    \noindent\usebox{\captionedmediabox}\par\smallskip
  \else
    #1
  \fi}
\begin{document}
"""
_TEX_SPECIAL = str.maketrans({
    "\\": r"\textbackslash{}", "{": r"\{", "}": r"\}", "$": r"\$", "%": r"\%",
    "#": r"\#", "&": r"\&", "_": r"\_", "^": r"\textasciicircum{}", "~": r"\textasciitilde{}",
})
_MEDIA = {"display_math", "figure", "table"}
_IMAGE_TYPES = {".png", ".jpg", ".jpeg"}
_HEADING = re.compile(r"^((?:\d+(?:\.\d+)*|[A-Z]\.\d+(?:\.\d+)*))\.?\s+")
_REFERENCE = re.compile(r"^(?:\d+(?:\.\d+)*\.?\s*)?(?:references|bibliography|works cited)\s*[.:]?\s*$", re.I)
_CAPTION = re.compile(r"^(fig(?:ure)?\.?|table)\s*([A-Z]?\d+(?:\.\d+)*[a-z]?)\s*[:.\-–—]?", re.I)
_CJK_CAPTION = re.compile(r"^([图表])\s*([A-Z]?\d+(?:\.\d+)*[a-z]?)", re.I)
_LIST = re.compile(r"^\s*([-+*•]|\d+[.)])\s+(.+)$")
_INLINE = re.compile(r"(?<!\\)\$([^$\n]+)\$|\*\*([^*\n]+)\*\*|(?<!\*)\*([^*\n]+)\*(?!\*)|`([^`\n]+)`|(https?://[^\s]+)")
_SAFE_MATH = re.compile(r"(?:\\[a-zA-Z]+|\\[,;:!{}\[\]_%| \\]|[a-zA-Z0-9\s{}^_+*=()\[\].,:<>/|!\-&'~;?])+\Z")
_SAFE_MATH_ENVS = {
    "aligned", "cases", "matrix", "pmatrix", "bmatrix", "vmatrix", "Bmatrix", "Vmatrix",
    "smallmatrix", "split", "gathered", "array", "subarray",
}
_TAG_RE = re.compile(r"\\tag\{([^{}]{1,32})\}")
_ENV_RE = re.compile(r"\\(begin|end)\{([a-zA-Z*]+)\}")
_MATH_COMMANDS = {
    "alpha", "beta", "gamma", "delta", "epsilon", "varepsilon", "zeta", "eta", "theta",
    "vartheta", "iota", "kappa", "lambda", "mu", "nu", "xi", "pi", "varpi", "rho", "varrho",
    "sigma", "varsigma", "tau", "upsilon", "phi", "varphi", "chi", "psi", "omega",
    "Gamma", "Delta", "Theta", "Lambda", "Xi", "Pi", "Sigma", "Upsilon", "Phi", "Psi", "Omega",
    "frac", "dfrac", "tfrac", "binom", "sqrt", "substack", "operatorname",
    "mathbb", "mathcal", "mathscr", "mathfrak", "mathrm", "mathbf", "mathit", "mathsf", "mathtt",
    "boldsymbol", "bm", "text", "textbf", "textit", "textrm", "textsf", "texttt", "mbox",
    "overline", "underline", "hat", "widehat", "tilde", "widetilde", "bar", "vec", "dot", "ddot",
    "acute", "grave", "check", "breve", "mathring", "overrightarrow", "overleftarrow",
    "sum", "prod", "int", "iint", "iiint", "oint", "lim", "limsup", "liminf",
    "min", "max", "arg", "argmax", "argmin", "sin", "cos", "tan", "cot", "sec", "csc",
    "arcsin", "arccos", "arctan", "sinh", "cosh", "tanh", "coth",
    "exp", "log", "ln", "lg", "sup", "inf", "det", "Pr", "gcd", "ker", "dim", "hom", "deg",
    "cdot", "times", "div", "pm", "mp", "ast", "star", "bullet", "circ", "oplus", "otimes",
    "cup", "cap", "bigcup", "bigcap", "bigoplus", "bigotimes", "bigwedge", "bigvee", "setminus",
    "subset", "subseteq", "supset", "supseteq", "in", "notin", "ni", "emptyset", "varnothing", "infty",
    "approx", "sim", "simeq", "cong", "equiv", "neq", "ne", "le", "leq", "ge", "geq", "ll", "gg",
    "prec", "succ", "preceq", "succeq", "propto", "triangleq", "doteq", "models", "vdash", "not",
    "land", "lor", "wedge", "vee", "neg", "lnot", "colon", "bmod", "pmod", "mod",
    "to", "rightarrow", "leftarrow", "Rightarrow", "Leftarrow", "leftrightarrow", "Leftrightarrow",
    "Longrightarrow", "Longleftarrow", "Longleftrightarrow", "implies", "iff", "mapsto", "hookrightarrow",
    "uparrow", "downarrow", "Updownarrow", "xrightarrow", "xleftarrow",
    "forall", "exists", "nexists", "partial", "nabla", "perp", "bot", "top", "parallel", "ell", "hbar", "prime",
    "langle", "rangle", "lfloor", "rfloor", "lceil", "rceil", "lvert", "rvert", "lVert", "rVert", "vert", "Vert",
    "left", "right", "middle", "big", "Big", "bigg", "Bigg", "bigl", "bigr", "Bigl", "Bigr", "bigm", "Bigm",
    "mid", "ldots", "cdots", "dots", "vdots", "ddots", "dagger", "ddagger", "diamond", "triangle", "square",
    "underbrace", "overbrace", "overset", "underset", "stackrel", "boxed",
    "quad", "qquad", "thinspace", "enspace", "limits", "nolimits", "displaystyle", "textstyle", "scriptstyle",
    "begin", "end",
}
_UNICODE_FROM_TEX = {macro.strip()[1:]: symbol for symbol, macro in UNICODE_OPERATORS.items() if macro.startswith("\\")}


@dataclass
class Unit:
    kind: str
    source: str = ""
    target: str = ""
    level: int = 1
    image: str | None = None
    image_width: float | None = None
    equation: str | None = None
    equation_tag: str | None = None
    rows: list = field(default_factory=list)
    translated_rows: list = field(default_factory=list)
    before: list["Unit"] = field(default_factory=list)
    after: list["Unit"] = field(default_factory=list)


def _clean(text: str) -> str:
    return "".join(
        char for char in unicodedata.normalize("NFC", text)
        if char in "\n\t" or unicodedata.category(char) not in {"Cc", "Cf", "Cs"}
    ).strip()


def _heading_level(block: dict, text: str) -> int:
    numbered = _HEADING.match(text)
    if numbered:
        return min(3, numbered[1].count(".") + 1)
    return min(3, str(block.get("section_path") or "").count(" / ") + 1)


def _paired(block: dict, bilingual: bool) -> Unit:
    left = original(block)
    if TOKEN.search(left):
        left = block.get("source_text") or TOKEN.sub("", left)
    left = _clean(left)
    right = _clean(translated(block))
    if TOKEN.search(right) or (block["block_type"] == "reference" and block.get("status") == "skipped"):
        right = ""
    kind = block["block_type"]
    if kind in {"title", "heading"}:
        left = re.sub(r"^#{1,6}\s+", "", left)
        right = re.sub(r"^#{1,6}\s+", "", right)
    if kind == "reference" and _REFERENCE.fullmatch(left):
        kind = "heading"
    if right and kind == "heading" and (number := _HEADING.match(left)):
        right = number[1] + " " + _HEADING.sub("", right, count=1)
    if right and kind == "caption" and (label := _CAPTION.match(left)):
        if target_label := _CJK_CAPTION.match(right) or _CAPTION.match(right):
            right = right[:target_label.start(2)] + label[2] + right[target_label.end(2):]
        else:
            right = ("表" if label[1].lower() == "table" else "图") + " " + label[2] + " " + right
    if left == right:
        right = ""
    return Unit(kind, left if bilingual else right or left, right if bilingual else "", _heading_level(block, left))


def _logical_pairs(unit: Unit) -> list[Unit]:
    left, right = unit.source.splitlines(), unit.target.splitlines()
    if unit.kind != "paragraph" or len(left) < 2 or not all(_LIST.match(line) for line in left):
        return [unit]
    if right and (len(left) != len(right) or not all(_LIST.match(line) for line in right)):
        return [unit]
    return [Unit(unit.kind, line, right[index] if right else "") for index, line in enumerate(left)]


def _prepare(source: ExportSource, root: Path) -> list[Unit]:
    entries = list(enumerate(source.blocks))
    media_ids = {block.get("id") for _, block in entries if block["block_type"] in _MEDIA and block.get("id")}
    captions = {}
    for index, block in entries:
        if block["block_type"] == "caption" and block.get("caption_of") in media_ids:
            captions.setdefault(block["caption_of"], []).append((index, block))
    units = []
    previous_block = None
    for index, block in entries:
        kind = block["block_type"]
        if kind == "header_footer" or (kind == "caption" and block.get("caption_of") in media_ids):
            continue
        pair = _paired(block, source.bilingual)
        if kind in _MEDIA:
            if kind == "display_math" and (equation := re.fullmatch(r"\$\$([\s\S]+)\$\$", (block.get("source_md") or "").strip())):
                raw_eq = equation[1].strip()
                if tag_match := _TAG_RE.search(raw_eq):
                    pair.equation_tag = tag_match[1].strip()
                    raw_eq = _TAG_RE.sub("", raw_eq).strip()
                pair.equation = _validated_math(raw_eq, display=True)
                if not pair.equation_tag and (number := EQUATION_NUMBER.search(block.get("source_text") or "")):
                    pair.equation_tag = number[0].strip()[1:-1]
            media = asset(source, block)
            if media and media.suffix.lower() in _IMAGE_TYPES:
                pair.image = f"images/asset-{index + 1:05d}{media.suffix.lower()}"
                bbox = block.get("bbox")
                if bbox and len(bbox) == 4 and 0 < bbox[2] - bbox[0] < 20000:
                    pair.image_width = bbox[2] - bbox[0]
                (root / "images").mkdir(exist_ok=True)
                shutil.copyfile(media, root / pair.image)
            pair.rows = rows_from_block(block)
            if pair.rows:
                target_rows = translated_rows(block, pair.rows)
                if not source.bilingual:
                    pair.rows = target_rows or pair.rows
                elif target_rows != pair.rows:
                    pair.translated_rows = target_rows
            for where, caption in captions.get(block.get("id"), []):
                (pair.before if where < index else pair.after).append(_paired(caption, source.bilingual))
            if kind == "table" and pair.rows and not (pair.before or pair.after):
                source_caption, _ = split_table_markdown(pair.source)
                target_caption, _ = split_table_markdown(pair.target)
                if source_caption or target_caption:
                    pair.before.append(Unit("caption", source_caption, target_caption))
        if not (pair.image or pair.source or pair.target or pair.rows or pair.before or pair.after):
            continue
        group = block.get("merge_group_id")
        if (kind == "paragraph" and group and previous_block and previous_block.get("merge_group_id") == group
                and block.get("merge_part", 0) == previous_block.get("merge_part", 0) + 1
                and units[-1].kind == "paragraph" and bool(units[-1].target) == bool(pair.target)
                and (source.bilingual or bool(translated(previous_block)) == bool(translated(block)))):
            previous = units[-1]
            previous.source = _join_prose(previous.source, pair.source)
            previous.target = _join_prose(previous.target, pair.target)
        else:
            units.extend(_logical_pairs(pair))
        previous_block = block
    return units


def _join_prose(first: str, second: str) -> str:
    if not first or not second:
        return first or second
    cjk = r"[\u2e80-\u9fff\uf900-\ufaff\uff00-\uffef]"
    separator = "" if re.search(cjk, first[-1] + second[0]) else " "
    return first + separator + second


def _balanced_envs(expr: str) -> bool:
    stack: list[str] = []
    for kind, name in _ENV_RE.findall(expr):
        if name not in _SAFE_MATH_ENVS:
            return False
        if kind == "begin":
            stack.append(name)
        else:
            if not stack or stack[-1] != name:
                return False
            stack.pop()
    return not stack


def _validated_math(value: str, *, display: bool = False) -> str | None:
    expr = to_latex(value).strip()
    if display:
        # Normalize top-level align/align* to aligned so it compiles cleanly inside equation*.
        expr = re.sub(r"\\begin\{align\*?\}", r"\\begin{aligned}", expr)
        expr = re.sub(r"\\end\{align\*?\}", r"\\end{aligned}", expr)
        expr = _TAG_RE.sub("", expr).strip()
    max_len = 1600 if display else 600
    if not (0 < len(expr) <= max_len and _SAFE_MATH.fullmatch(expr)):
        return None
    if "^^" in expr or "__" in expr:
        return None
    if not (set(re.findall(r"\\([a-zA-Z]+)", expr)) <= _MATH_COMMANDS):
        return None
    if expr.count(r"\left") != expr.count(r"\right"):
        return None
    # Check brace balance (ignoring escaped \{ and \})
    depth = 0
    for idx, ch in enumerate(expr):
        if idx > 0 and expr[idx - 1] == "\\":
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < 0:
                return None
    if depth != 0 or not _balanced_envs(expr):
        return None
    if not display and ("&" in expr or r"\\" in expr):
        return None
    return expr


def _math(value: str, plain: bool = False) -> str:
    if not plain and (expr := _validated_math(value)):
        return r"\(" + expr + r"\)"
    return _math_text(value).translate(_TEX_SPECIAL)


def _math_text(value):
    return re.sub(r"\\([a-zA-Z]+)\s*", lambda match: _UNICODE_FROM_TEX.get(match[1], match[0]), value)


def _inline(text: str, plain_math: bool = False) -> str:
    parts = []
    edge = 0
    for match in _INLINE.finditer(text):
        parts.append(text[edge:match.start()].translate(_TEX_SPECIAL))
        if match[1]:
            parts.append(_math(match[1], plain_math))
        elif match[2]:
            parts.append(r"\textbf{" + match[2].translate(_TEX_SPECIAL) + "}")
        elif match[3]:
            parts.append(r"\emph{" + match[3].translate(_TEX_SPECIAL) + "}")
        elif match[4]:
            parts.append(r"\texttt{" + match[4].translate(_TEX_SPECIAL) + "}")
        else:
            parts.append(r"\allowbreak{}".join(part.translate(_TEX_SPECIAL) for part in re.split(r"(?<=[/._-])", match[5])))
        edge = match.end()
    parts.append(text[edge:].translate(_TEX_SPECIAL))
    return "".join(parts)


def _latex_lines(text, plain_math):
    lines = []
    for line in text.splitlines():
        if match := _LIST.match(line):
            label = r"\textbullet" if match[1] in {"-", "+", "*", "•"} else match[1]
            lines.append(r"\noindent\hangindent=1.3em " + label + r"\enspace " + _inline(match[2], plain_math) + r"\par")
        elif line.strip():
            lines.append(_inline(line, plain_math) + r"\par")
    return "\n".join(lines)


def _latex_text(unit, plain_math):
    title = unit.kind == "title"
    heading = title or unit.kind == "heading"
    style = r"\paperheading\Large\bfseries" if title or unit.level == 1 else r"\paperheading\large\bfseries"
    lines = []
    if heading:
        lines.extend([r"\reserveheading", r"\addvspace{8pt}" if not title else ""])
    if unit.source:
        text = _latex_lines(unit.source, plain_math)
        if heading:
            text = "{" + style + r"\noindent " + text + "}" + r"\nopagebreak[4]"
        elif unit.kind == "caption":
            text = r"{\small " + text + "}"
        lines.append(text)
    if unit.target:
        text = _latex_lines(unit.target, plain_math)
        if heading:
            text = "{" + style + r"\noindent " + text + "}"
        elif unit.kind == "caption":
            text = r"{\small " + text + "}"
        lines.extend([r"\begin{translation}", text, r"\end{translation}"])
    elif unit.source and not heading:
        lines.append(r"\smallskip")
    return "\n".join(lines)


def _table_tex(rows, plain_math: bool = False):
    columns = max(map(len, rows), default=0)
    if not columns:
        return ""
    if columns > 10:
        return "\n".join(_latex_lines("  |  ".join(str(value) if value is not None else "" for value in row), plain_math) for row in rows)
    lines = [r"\noindent\begin{tabularx}{\linewidth}{" + "X" * columns + "}", r"\toprule"]
    for index, row in enumerate(rows):
        cells = [_inline(str(value) if value is not None else "", plain_math) for value in row] + [""] * (columns - len(row))
        lines.append(" & ".join(cells) + r" \tabularnewline")
        if index == 0 and len(rows) > 1:
            lines.append(r"\midrule")
    return "\n".join([*lines, r"\bottomrule", r"\end{tabularx}\par\smallskip"])


def _latex_unit(unit, plain_math):
    if unit.kind not in _MEDIA:
        return _latex_text(unit, plain_math)
    if unit.equation and not plain_math:
        tag = r"\tag{" + unit.equation_tag.translate(_TEX_SPECIAL) + "}" if unit.equation_tag else ""
        media = r"\begin{equation*}" + unit.equation + tag + r"\end{equation*}"
    elif unit.image:
        max_height = r".23\textheight" if unit.kind == "display_math" else r".68\textheight"
        width_limit = 225 if unit.kind == "display_math" else 453
        natural_width = unit.image_width or width_limit
        image_width = f"{min(natural_width, width_limit):.1f}pt"
        media = (r"\begin{center}\includegraphics[width=" + image_width + ",height=" + max_height
                 + r",keepaspectratio]{" + unit.image + r"}\end{center}")
    elif unit.kind == "table" and (unit.translated_rows or unit.rows):
        if unit.translated_rows and unit.rows and not unit.image:
            media = _table_tex(unit.rows, plain_math) + "\n\n" + r"\begin{translation}" + "\n" + _table_tex(unit.translated_rows, plain_math) + "\n" + r"\end{translation}"
        else:
            media = _table_tex(unit.translated_rows or unit.rows, plain_math)
    elif unit.kind == "display_math":
        math = unit.source.strip("$")
        media = r"\begin{center}" + _math(math, plain_math) + r"\end{center}"
    else:
        media = _latex_text(unit, plain_math)
    before = [_latex_text(part, plain_math) for part in unit.before]
    after = [_latex_text(part, plain_math) for part in unit.after]
    contents = "\n\n".join([*before, media, *after])
    if (unit.image or unit.rows) and (before or after):
        return "\\captionedmedia{\n" + contents + "\n}"
    return contents


def _write_tex(root: Path, units: list[Unit], plain_math: bool = False):
    with (root / "main.tex").open("w", encoding="utf-8") as stream:
        stream.write(_TEX)
        for unit in units:
            stream.write(_latex_unit(unit, plain_math))
            stream.write("\n\n")
        stream.write("\\end{document}\n")


def export_latex(source: ExportSource, destination: Path) -> None:
    with TemporaryDirectory(prefix="paper-doc2x-latex-") as directory:
        root = Path(directory)
        units = _prepare(source, root)
        _write_tex(root, units)
        with ZipFile(destination, "w", ZIP_DEFLATED) as archive:
            archive.write(root / "main.tex", "main.tex")
            for unit in units:
                if unit.image and not unit.equation:
                    archive.write(root / unit.image, unit.image)


def _compile(root: Path) -> bool:
    engine = shutil.which("xelatex")
    if not engine and Path("/Library/TeX/texbin/xelatex").is_file():
        engine = "/Library/TeX/texbin/xelatex"
    if not engine:
        return False
    pdf = root / "main.pdf"
    pdf.unlink(missing_ok=True)
    env = {
        **os.environ,
        "PATH": str(Path(engine).parent) + os.pathsep + os.environ.get("PATH", ""),
        "openout_any": "p",
        "shell_escape_commands": "kpsewhich",
    }
    try:
        dist = subprocess.run(
            ["kpsewhich", "-var-value=TEXMFDIST"], cwd=root, env=env,
            capture_output=True, text=True, timeout=5, check=False,
        )
        # Match the kernel package to the precompiled format when a newer
        # personal texmf tree shadows the distribution's expl3.
        kernel = Path(dist.stdout.strip()) / "tex/latex/l3kernel"
        if dist.returncode == 0 and kernel.is_absolute() and (kernel / "expl3.sty").is_file():
            env["TEXINPUTS"] = str(kernel) + "//" + os.pathsep + env.get("TEXINPUTS", "")
        result = subprocess.run(
            [engine, "-shell-restricted", "-interaction=nonstopmode", "-halt-on-error", "main.tex"],
            cwd=root, env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=150, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and pdf.is_file() and pdf.stat().st_size > 0


def _html_text(unit: Unit) -> str:
    tag = "h1" if unit.kind == "title" else f"h{unit.level + 1}" if unit.kind == "heading" else "p"

    def body(text):
        text = re.sub(r"\$+([^$\n]+)\$+", lambda match: _math_text(match[1]), text)
        return escape(text).replace("\n", "<br>")

    left = f"<{tag}>{body(unit.source)}</{tag}>" if unit.source else ""
    right = f'<div class="translation"><{tag}>{body(unit.target)}</{tag}></div>' if unit.target else ""
    return left + right


def _html_unit(unit):
    if unit.kind not in _MEDIA:
        return _html_text(unit)
    if unit.image:
        width_limit = 225 if unit.kind == "display_math" else 453
        image_width = min(unit.image_width or width_limit, width_limit)
        body = f'<div class="media"><img style="width:{image_width:.1f}pt" src="{unit.image}"></div>'
    elif unit.kind == "table" and unit.rows:
        body = "<table>" + "".join(
            "<tr>" + "".join(f"<td>{escape(str(cell) if cell is not None else '')}</td>" for cell in row) + "</tr>"
            for row in unit.rows
        ) + "</table>"
    else:
        body = _html_text(unit)
    return "".join([*map(_html_text, unit.before), body, *map(_html_text, unit.after)])


def _write_fallback(root: Path, units: list[Unit], destination: Path):
    css = """
        body {font-size:10pt;font-family:serif;line-height:1.22}
        p {margin:0 0 6pt;text-indent:1.7em}
        h1,h2,h3,h4 {font-size:14pt;margin:9pt 0 4pt}
        h3,h4 {font-size:12pt}
        .translation {background-color:#f0f0f0;border:.35pt solid #c2c2c2;padding:5pt 8pt;margin:3pt 0 6pt}
        .translation p,.translation h1,.translation h2,.translation h3,.translation h4 {margin:0;text-indent:0}
        .media {text-align:center;margin:5pt 0}
        img {max-width:100%;max-height:445pt}
        table {border-collapse:collapse;width:100%;margin:4pt 0}
        td {border-bottom:.35pt solid #999;padding:2pt}
    """
    paper = fitz.paper_rect("a4")
    inset = 25 * 72 / 25.4
    content = fitz.Rect(inset, inset, paper.width - inset, paper.height - inset)
    story = fitz.Story("".join(_html_unit(unit) for unit in units), user_css=css, archive=fitz.Archive(str(root)))
    fallback = root / "fallback.pdf"
    writer = fitz.DocumentWriter(str(fallback))
    try:
        story.write(writer, lambda _index, _filled: (paper, content, fitz.Identity))
    finally:
        writer.close()
    with fitz.open(fallback) as doc:
        for page in doc:
            page.insert_textbox(fitz.Rect(0, paper.height - 40, paper.width, paper.height - 22),
                                str(page.number + 1), fontsize=9, fontname="tiro", align=1)
        doc.subset_fonts()
        doc.save(destination, garbage=4, deflate=True, deflate_fonts=True)


def export_reflowed(source: ExportSource, destination: Path) -> None:
    with TemporaryDirectory(prefix="paper-doc2x-reflow-") as directory:
        root = Path(directory)
        units = _prepare(source, root)
        _write_tex(root, units)
        if _compile(root):
            shutil.copyfile(root / "main.pdf", destination)
            return
        _write_tex(root, units, plain_math=True)
        if _compile(root):
            shutil.copyfile(root / "main.pdf", destination)
            return
        _write_fallback(root, units, destination)
