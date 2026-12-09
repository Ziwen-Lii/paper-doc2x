from pathlib import Path
import re
from xml.etree import ElementTree

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.image.image import Image
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Mm, Pt
from latex2mathml.converter import convert

from .common import ExportSource, asset, original, translated
from .tabular import rows_from_block, translated_rows

INLINE_FORMULA = re.compile(r"(?<!\\)(?:\$(?!\$)([^$\n]+?)\$(?!\$)|\\\((.+?)\\\))")
EQUATION_NUMBER = re.compile(r"\(([A-Z]?\d+(?:\.\d+)*[a-z]?)\)\s*$")
INVALID_XML = re.compile(r"[\x00-\x08\x0B\x0C\x0E-\x1F\uD800-\uDFFF\uFFFE\uFFFF]")
TRANSLATED_STYLE = "Translated Text"
MATHML_GROUPS = {"math", "mrow", "mstyle", "semantics", "mtd"}
MATHML_TOKENS = {"mi", "mn", "mo", "mtext"}
MATHML_FUNCTIONS = {
    "msub": ("sSub", ("e", "sub")),
    "msup": ("sSup", ("e", "sup")),
    "msubsup": ("sSubSup", ("e", "sub", "sup")),
    "munder": ("limLow", ("e", "lim")),
    "mover": ("limUpp", ("e", "lim")),
}
MATH_STYLES = {"normal": "p", "bold": "b", "italic": "i", "bold-italic": "bi"}
ACCENTS = {"^": "\u0302", "~": "\u0303", "¯": "\u0304", "→": "\u20d7", "˙": "\u0307"}


def _clean(text: str) -> str:
    return INVALID_XML.sub("", text)


def _math_element(name, *children, value=None):
    element = OxmlElement("m:" + name)
    if value is not None:
        element.set(qn("m:val"), value)
    for child in children:
        element.append(child)
    return element


def _math_run(text, *, normal=False, variant=None):
    run = _math_element("r")
    if normal:
        run.append(_math_element("rPr", _math_element("nor")))
    elif variant in MATH_STYLES:
        run.append(_math_element("rPr", _math_element("sty", value=MATH_STYLES[variant])))
    elif variant in {"double-struck", "fraktur", "monospace", "script", "sans-serif"}:
        run.append(_math_element("rPr", _math_element("scr", value=variant)))
    value = _math_element("t")
    value.set(qn("xml:space"), "preserve")
    value.text = _clean(text)
    run.append(value)
    return run


def _tag(element):
    return element.tag.rsplit("}", 1)[-1]


def _math_argument(name, element):
    return _math_element(name, *_math_nodes(element))


def _flat_nodes(children):
    return [rendered for child in children for rendered in _math_nodes(child)]


def _math_nodes(node):
    # The mappings follow Microsoft 365's Office Math/MathML representations.
    # https://learn.microsoft.com/en-us/office/math/mathml
    tag = _tag(node)
    children = list(node)
    if tag in MATHML_GROUPS:
        if (tag == "mrow" and len(children) >= 3 and children[0].get("form") == "prefix"
                and children[-1].get("form") == "postfix"
                and children[0].get("fence") == children[-1].get("fence") == "true"):
            begin = children[0].text or ""
            end = children[-1].text or ""
            return [_math_element(
                "d",
                _math_element("dPr", _math_element("begChr", value=begin), _math_element("endChr", value=end)),
                _math_element("e", *_flat_nodes(children[1:-1])),
            )]
        return _flat_nodes(children)
    if tag in MATHML_TOKENS:
        value = node.text or ""
        if tag == "mi" and re.fullmatch(r"\\[A-Za-z]+", value):
            raise ValueError("Unsupported TeX command")
        return [_math_run(value, normal=tag == "mtext", variant=node.get("mathvariant"))]
    if tag in {"annotation", "annotation-xml"}:
        return []
    if tag == "mspace":
        return [_math_run("\u2009", normal=True)]
    if tag == "mfrac":
        top, bottom = children
        properties = []
        if node.get("linethickness") in {"0", "0px", "0pt"}:
            properties.append(_math_element("fPr", _math_element("type", value="noBar")))
        return [_math_element("f", *properties, _math_argument("num", top), _math_argument("den", bottom))]
    if tag == "msqrt":
        return [_math_element(
            "rad", _math_element("radPr", _math_element("degHide", value="1")),
            _math_element("deg"), _math_element("e", *_flat_nodes(children)),
        )]
    if tag == "mroot":
        radicand, degree = children
        return [_math_element("rad", _math_argument("deg", degree), _math_argument("e", radicand))]
    if tag == "mover" and node.get("accent") == "true":
        base, accent = children
        character = accent.text or ""
        return [_math_element(
            "acc", _math_element("accPr", _math_element("chr", value=ACCENTS.get(character, character))),
            _math_argument("e", base),
        )]
    if tag in MATHML_FUNCTIONS:
        function, arguments = MATHML_FUNCTIONS[tag]
        return [_math_element(
            function, *(_math_argument(name, child) for name, child in zip(arguments, children, strict=True)),
        )]
    if tag == "munderover":
        base, under, over = children
        lower = _math_element("limLow", _math_argument("e", base), _math_argument("lim", under))
        return [_math_element("limUpp", _math_element("e", lower), _math_argument("lim", over))]
    if tag == "mtable":
        rows = []
        for row in children:
            if _tag(row) != "mtr":
                raise ValueError("Unsupported MathML matrix row")
            rows.append(_math_element("mr", *(_math_argument("e", cell) for cell in row)))
        return [_math_element("m", *rows)]
    raise ValueError(f"Unsupported MathML element {tag}")


def _office_math(tex, *, display=False, label=""):
    try:
        cleaned = re.sub(r"\\tag\{[^{}]{1,32}\}", "", tex)
        cleaned = re.sub(r"\\(?:q?quad|displaystyle|limits|nolimits)\b", " ", cleaned).strip()
        if not cleaned:
            return None
        markup = ElementTree.fromstring(convert(cleaned, display="block" if display else "inline"))
        nodes = _math_nodes(markup)
        if not nodes:
            return None
        equation = _math_element("oMath", *nodes)
        if label:
            equation.append(_math_run("   (" + label + ")", normal=True))
        if display:
            return _math_element("oMathPara", equation)
        return equation
    except Exception:
        # Unsupported TeX remains readable, or is shown using the authoritative PDF crop.
        return None


INLINE_MARKUP = re.compile(r"\*\*([^*\n]+)\*\*|(?<!\*)\*([^*\n]+)\*(?!\*)|`([^`\n]+)`")


def _add_plain_or_styled(paragraph, segment: str):
    pos = 0
    for match in INLINE_MARKUP.finditer(segment):
        if pos < match.start():
            paragraph.add_run(segment[pos:match.start()])
        if match[1] is not None:
            run = paragraph.add_run(match[1])
            run.bold = True
        elif match[2] is not None:
            run = paragraph.add_run(match[2])
            run.italic = True
        else:
            run = paragraph.add_run(match[3])
            run.font.name = "Menlo"
        pos = match.end()
    if pos < len(segment):
        paragraph.add_run(segment[pos:])


def _add_text(paragraph, text):
    text = _clean(text)
    previous = 0
    for match in INLINE_FORMULA.finditer(text):
        if previous < match.start():
            _add_plain_or_styled(paragraph, text[previous:match.start()])
        tex = match[1] or match[2]
        if (equation := _office_math(tex)) is not None:
            paragraph._p.append(equation)
        else:
            run = paragraph.add_run(tex)
            run.font.name = "Cambria Math"
            run.italic = True
        previous = match.end()
    if previous < len(text):
        _add_plain_or_styled(paragraph, text[previous:])


def _set_font(style, font, size=None):
    style.font.name = font
    if size is not None:
        style.font.size = Pt(size)
    style.element.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), "Songti SC")


def _prepare_document(source):
    document = Document()
    document.core_properties.title = _clean(source.document.get("title") or "")
    page = document.sections[0]
    page.page_width, page.page_height = Mm(210), Mm(297)
    page.left_margin = page.right_margin = Mm(23)
    page.top_margin = page.bottom_margin = Mm(24)
    normal = document.styles["Normal"]
    _set_font(normal, "Times New Roman", 11)
    normal.paragraph_format.space_after = Pt(5)
    normal.paragraph_format.line_spacing = 1.15
    for name in ("Title", "Caption", *(f"Heading {i}" for i in range(1, 10))):
        _set_font(document.styles[name], "Times New Roman")
    target = document.styles.add_style(TRANSLATED_STYLE, WD_STYLE_TYPE.PARAGRAPH)
    target.base_style = normal
    target.paragraph_format.space_after = Pt(10)
    target.paragraph_format.left_indent = Mm(2)
    target.paragraph_format.right_indent = Mm(2)
    shade = OxmlElement("w:shd")
    shade.set(qn("w:fill"), "F1F3F5")
    target.element.get_or_add_pPr().append(shade)
    return document


def _picture(document, path):
    image = Image.from_file(str(path))
    if not image.width or not image.height:
        return
    width = min(image.width, Inches(6.4), Inches(7.5) * image.width / image.height)
    document.add_picture(str(path), width=int(width))
    document.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER


def _display(document, source, block):
    raw = (block.get("source_md") or "").strip()
    label = EQUATION_NUMBER.search(block.get("source_text", ""))
    tex = raw[2:-2].strip() if raw.startswith("$$") and raw.endswith("$$") and len(raw) > 4 else ""
    equation = _office_math(tex, display=True, label=label[1] if label else "") if tex else None
    if equation is not None:
        paragraph = document.add_paragraph()
        paragraph._p.append(equation)
    elif file := asset(source, block):
        _picture(document, file)
    else:
        paragraph = document.add_paragraph()
        paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        text = tex or original(block)
        if tex and label:
            text += f" ({label[1]})"
        run = paragraph.add_run(_clean(text))
        run.font.name = "Cambria Math"
        run.italic = True


def _table(document, source, block):
    rows = rows_from_block(block)
    if not rows:
        if file := asset(source, block):
            _picture(document, file)
        elif text := original(block):
            _add_text(document.add_paragraph(), text)
        return
    target = translated_rows(block, rows)
    main = target if target and not source.bilingual else rows
    table = document.add_table(rows=len(main), cols=max(map(len, main)))
    table.style = "Table Grid"
    for row_index, row in enumerate(main):
        for col_index, text in enumerate(row):
            cell = table.cell(row_index, col_index)
            paragraph = cell.paragraphs[0]
            _add_text(paragraph, text)
            if row_index == 0:
                for run in paragraph.runs:
                    run.bold = True
            if target and source.bilingual:
                translation = target[row_index][col_index]
                if translation and translation != text:
                    _add_text(cell.add_paragraph(style=TRANSLATED_STYLE), translation)
    repeat = OxmlElement("w:tblHeader")
    table.rows[0]._tr.get_or_add_trPr().append(repeat)


def export_docx(source: ExportSource, destination: Path) -> None:
    document = _prepare_document(source)
    for block in source.blocks:
        kind = block["block_type"]
        if kind == "header_footer":
            continue
        if kind == "display_math":
            _display(document, source, block)
            continue
        if kind == "figure":
            if file := asset(source, block):
                _picture(document, file)
            continue
        if kind == "table":
            _table(document, source, block)
            continue

        primary = original(block).strip()
        target = translated(block).strip()
        main = (primary or target) if source.bilingual else (target or primary)
        if not main:
            continue
        style = "Normal"
        if kind == "title":
            style = "Title"
        elif kind == "heading":
            section = (block.get("section_path") or "").strip()
            level = min(9, max(1, len(section.split(" / ")) if section else 1))
            style = f"Heading {level}"
        elif kind in {"caption", "footnote"}:
            style = "Caption"
        if kind in {"title", "heading"}:
            main = re.sub(r"^#{1,6}\s+", "", main)
            target = re.sub(r"^#{1,6}\s+", "", target)
        _add_text(document.add_paragraph(style=style), main)
        if source.bilingual and primary and target and primary != target:
            _add_text(document.add_paragraph(style=TRANSLATED_STYLE), target)
    document.save(destination)
