from zipfile import ZipFile

from docx import Document
from lxml import etree
from openpyxl import load_workbook
import pytest

from backend.app.exporters.common import ExportSource
from backend.app.exporters.docx_export import export_docx
from backend.app.exporters.markdown_zip import export_markdown
from backend.app.exporters.xlsx_export import export_xlsx
from backend.app.parser.pdf_pipeline import parse_pdf
from backend.tests.pdf_fixture import LEFT_FIRST, REFERENCE, make_academic_pdf


@pytest.fixture(scope="module")
def source(tmp_path_factory):
    root = tmp_path_factory.mktemp("structured-exports")
    pdf = make_academic_pdf(root / "paper.pdf")
    blocks = [block for page in parse_pdf(pdf, root / "assets") for block in page["blocks"]]
    title = next(block for block in blocks if block["block_type"] == "title")
    title["translated_md"] = "学术文档结构与阅读顺序"
    paragraph = next(block for block in blocks if block["source_text"].startswith(LEFT_FIRST))
    paragraph["translated_md"] = "左栏先介绍实验设置。公式 [[MATH_0]] 见引文 [[CITE_0]]。"
    table = next(block for block in blocks if block["block_type"] == "table")
    table["table"][1][0] = "=SUM(1,2)"
    table["translated_md"] = "| 方法 | 得分 | 数量 |\n| --- | --- | --- |\n| 基线 | 0.72 | 24 |\n| 变体 | 0.85 | 26 |"
    equations = [block for block in blocks if block["block_type"] == "display_math"]
    equations[0]["source_md"] = r"$$\frac{x^{12}}{\sqrt{3}}$$"
    equations[1]["source_md"] = ""
    return ExportSource({"title": "Synthetic Structure"}, pdf, blocks)


def test_word_roundtrip_preserves_bilingual_text_native_equations_and_figures(source, tmp_path):
    path = tmp_path / "paper.docx"
    export_docx(source, path)
    doc = Document(path)
    paragraphs = [p for p in doc.paragraphs if p.text]
    assert paragraphs[0].style.name == "Title"
    assert paragraphs[1].text == "学术文档结构与阅读顺序"
    body_index = next(i for i, paragraph in enumerate(paragraphs) if paragraph.text.startswith(LEFT_FIRST))
    assert paragraphs[body_index + 1].style.name == "Translated Text"
    assert paragraphs[body_index + 1].text.startswith("左栏先介绍实验设置。")
    assert any(paragraph.text == REFERENCE for paragraph in paragraphs)
    assert doc.tables[0].cell(0, 0).text == "Method\n方法"
    assert len(doc.inline_shapes) == 7

    with ZipFile(path) as archive:
        xml = etree.fromstring(archive.read("word/document.xml"))
    ns = {"m": "http://schemas.openxmlformats.org/officeDocument/2006/math"}
    assert len(xml.xpath("//m:oMathPara", namespaces=ns)) == 2
    assert xml.xpath("//m:oMathPara//m:f/m:num/m:sSup/m:sup/m:r/m:t/text()", namespaces=ns) == ["12"]
    assert xml.xpath("//m:oMathPara//m:f/m:den/m:rad/m:e/m:r/m:t/text()", namespaces=ns) == ["3"]
    assert xml.xpath("//m:oMathPara//m:t[contains(., '(1)')]", namespaces=ns)
    assert xml.xpath("//m:oMath[not(parent::m:oMathPara)]/m:sSup", namespaces=ns)
    assert "[[MATH_" not in etree.tostring(xml, encoding="unicode")
    assert "[[CITE_" not in etree.tostring(xml, encoding="unicode")

    target_only = tmp_path / "paper_zh.docx"
    export_docx(ExportSource(source.document, source.source_pdf, source.blocks, False), target_only)
    target_doc = Document(target_only)
    assert target_doc.paragraphs[0].text == "学术文档结构与阅读顺序"
    assert target_doc.tables[0].cell(0, 0).text == "方法"


def test_xlsx_roundtrip_preserves_formula_like_text_and_table_names(source, tmp_path):
    path = tmp_path / "tables.xlsx"
    export_xlsx(source, path)
    book = load_workbook(path)
    assert book.sheetnames == ["Table_1_p1", "Table_2_p2", "Table_3_p3"]
    first = book.worksheets[0]
    assert first["A2"].value == "=SUM(1,2)"
    assert first["A2"].data_type == "s"
    assert first["B2"].value == "0.72" and first["B2"].data_type == "s"
    assert first.freeze_panes == "A2"
    assert first.column_dimensions["A"].width >= 12
    book.close()


def test_markdown_bilingual_and_target_only_zips_have_working_relative_images(source, tmp_path):
    for bilingual, filename in ((True, "paper_bilingual.md"), (False, "paper_zh.md")):
        path = tmp_path / filename.replace(".md", ".zip")
        export_markdown(ExportSource(source.document, source.source_pdf, source.blocks, bilingual), path)
        with ZipFile(path) as archive:
            names = archive.namelist()
            markdown = archive.read(filename).decode()
            assert len(names) == len(set(names)) == 8
            assert all(name == filename or name.startswith("images/") for name in names)
            for name in names[1:]:
                assert f"]({name})" in markdown and archive.read(name).startswith(b"\x89PNG")
        assert REFERENCE in markdown
        assert r"\frac{x^{12}}{\sqrt{3}} \tag{1}" in markdown
        assert "[[MATH_" not in markdown and "[[CITE_" not in markdown
        if bilingual:
            assert markdown.index(LEFT_FIRST) < markdown.index("左栏先介绍实验设置。")
            assert "| Method<br>方法 | Score<br>得分 | Count<br>数量 |" in markdown
        else:
            assert markdown.startswith("# 学术文档结构与阅读顺序")
            assert "| 方法 | 得分 | 数量 |" in markdown
