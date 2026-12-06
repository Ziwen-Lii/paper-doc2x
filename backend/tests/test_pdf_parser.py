import json
from pathlib import Path
import re
import subprocess
import sys

import pymupdf as fitz
import pytest

from backend.app.parser.pdf_pipeline import parse_pdf
from backend.tests.pdf_fixture import (
    APPENDIX_TEXT,
    LEFT_FIRST,
    LEFT_SECOND,
    MERGE_FIRST,
    MERGE_SECOND,
    REFERENCE,
    RIGHT_FIRST,
    RIGHT_SECOND,
    RUNNING_HEAD,
    make_academic_pdf,
)


@pytest.fixture(scope="module")
def academic_pages(tmp_path_factory):
    root = tmp_path_factory.mktemp("academic")
    pdf = make_academic_pdf(root / "academic.pdf")
    return root, list(parse_pdf(pdf, root / "assets"))


def _normalized(text):
    return " ".join(text.split())


def _block(page, prefix):
    return next(block for block in page["blocks"] if _normalized(block["source_text"]).startswith(prefix))


def test_two_column_academic_reading_order(academic_pages):
    _, pages = academic_pages
    first = pages[0]
    anchors = [_block(first, prefix) for prefix in (LEFT_FIRST, LEFT_SECOND, RIGHT_FIRST, RIGHT_SECOND)]
    order = [block["order_idx"] for block in anchors]
    assert order == sorted(set(order)), order
    assert [block["col_idx"] for block in anchors] == [0, 0, 1, 1]
    assert anchors[2]["bbox"][1] < anchors[0]["bbox"][1]
    assert (first["page_no"], first["width"], first["height"]) == (1, 595, 842)


def test_three_column_reading_order(tmp_path):
    path = tmp_path / "three-columns.pdf"
    with fitz.open() as pdf:
        page = pdf.new_page(width=595, height=842)
        for col, label in reversed(list(enumerate(("Left", "Middle", "Right")))):
            for row, stage in enumerate(("first", "second")):
                x = 45 + 175 * col
                y = 125 + 70 * row - 12 * col
                region = fitz.Rect(x, y, x + 151, y + 54)
                text = f"{label} {stage} analytical paragraph includes enough content."
                assert page.insert_textbox(region, text, fontsize=11) >= 0
        pdf.save(path)

    page = next(iter(parse_pdf(path, tmp_path / "assets")))
    labels = ("Left", "Middle", "Right")
    anchors = [_block(page, f"{label} {stage}") for label in labels for stage in ("first", "second")]
    assert [block["col_idx"] for block in anchors] == [0, 0, 1, 1, 2, 2]
    order = [block["order_idx"] for block in anchors]
    assert order == sorted(order)


def test_recurring_headers_and_page_numbers_are_skipped(academic_pages):
    _, pages = academic_pages
    assert len(pages) == 5
    for number, page in enumerate(pages, start=1):
        for prefix in (RUNNING_HEAD, f"Page {number}"):
            block = _block(page, prefix)
            assert (block["block_type"], block["status"]) == ("header_footer", "skipped")


def test_formula_and_citation_placeholders(academic_pages):
    root, pages = academic_pages
    inline = _block(pages[0], LEFT_FIRST)
    tokens = set(re.findall(r"\[\[(?:MATH|CITE)_\d+\]\]", inline["source_md"]))
    assert {"[[MATH_0]]", "[[CITE_0]]"} <= tokens
    assert tokens == set(inline["placeholders"])
    assert "x^2" in inline["placeholders"]["[[MATH_0]]"]
    assert inline["placeholders"]["[[CITE_0]]"] == "[1, 3-5]"
    assert "(Vaswani et al., 2017)" in _block(pages[0], LEFT_SECOND)["placeholders"].values()

    equation = _block(pages[0], "y = x + 1 (1)")
    assert (equation["block_type"], equation["status"]) == ("display_math", "skipped")
    assert (root / equation["asset_path"]).is_file()


def test_baseline_shifted_multi_character_math(tmp_path):
    path = tmp_path / "scripts.pdf"
    with fitz.open() as pdf:
        page = pdf.new_page()
        page.insert_htmlbox(
            fitz.Rect(40, 120, 470, 200),
            "The measured variable x<sup>12</sup> depends on y<sub>34</sub> [2].",
        )
        pdf.save(path)

    page = next(iter(parse_pdf(path, tmp_path / "assets")))
    block = _block(page, "The measured variable")
    assert block["placeholders"] == {
        "[[MATH_0]]": "$x^{12}$",
        "[[MATH_1]]": "$y_{34}$",
        "[[CITE_0]]": "[2]",
    }


def test_cross_page_paragraph_continuation(academic_pages):
    _, pages = academic_pages
    start = _block(pages[0], MERGE_FIRST)
    end = _block(pages[1], MERGE_SECOND)
    assert start["merge_group_id"] and start["merge_group_id"] == end["merge_group_id"]
    assert (start["merge_part"], end["merge_part"]) == (0, 1)


def test_references_end_at_appendix(academic_pages):
    _, pages = academic_pages
    assert _block(pages[3], REFERENCE)["block_type"] == "reference"
    assert _block(pages[4], APPENDIX_TEXT)["block_type"] == "paragraph"


def test_lettered_appendix_exits_bibliography(tmp_path):
    path = tmp_path / "lettered-appendix.pdf"
    heading = "A Real-Stream Experimental Protocol"
    with fitz.open() as pdf:
        references = pdf.new_page()
        references.insert_text((48, 125), "References", fontsize=14, fontname="hebo")
        references.insert_text((48, 160), REFERENCE, fontsize=11)
        appendix = pdf.new_page()
        appendix.insert_text((48, 125), heading, fontsize=14, fontname="hebo")
        appendix.insert_text((48, 160), APPENDIX_TEXT, fontsize=11)
        pdf.save(path)

    references, appendix = list(parse_pdf(path, tmp_path / "assets"))
    assert _block(references, REFERENCE)["status"] == "skipped"
    assert _block(appendix, heading)["block_type"] == "heading"
    content = _block(appendix, APPENDIX_TEXT)
    assert (content["block_type"], content["status"], content["section_path"]) == ("paragraph", "pending", heading)


def test_detects_table_and_crops_raster_and_vector_figures(academic_pages):
    root, pages = academic_pages
    page = pages[0]
    tables = [block for block in page["blocks"] if block["block_type"] == "table"]
    assert len(tables) == 1
    assert tables[0]["table"] == [
        ["Method", "Score", "Count"], ["Baseline", "0.72", "24"], ["Variant", "0.85", "26"]
    ]
    assert "| Method" in tables[0]["source_md"]
    assert (root / tables[0]["asset_path"]).is_file()

    figures = sorted(
        (block for block in page["blocks"] if block["block_type"] == "figure"),
        key=lambda block: block["bbox"][0],
    )
    assert len(figures) == 2
    for figure in figures:
        assert (root / figure["asset_path"]).is_file()
    for name, target in zip(("Figure 1:", "Figure 2:", "Table 1:"), (*figures, tables[0]), strict=True):
        caption = _block(page, name)
        assert caption["block_type"] == "caption"
        assert caption["caption_of"] == target["id"]


def test_100_page_memory_gate(tmp_path):
    pdf = make_academic_pdf(tmp_path / "100-page-academic.pdf", 100)
    result = subprocess.run(
        [sys.executable, "-m", "backend.tests.benchmark_pdf", str(pdf), str(tmp_path / "assets")],
        cwd=Path(__file__).resolve().parents[2],
        check=True,
        capture_output=True,
        text=True,
        timeout=120,
    )
    stats = json.loads(result.stdout.splitlines()[-1])
    print(json.dumps(stats, sort_keys=True))
    assert stats["pages"] == 100
    assert stats["blocks"]["display_math"] == 98
    assert stats["blocks"]["table"] == 98
    assert stats["blocks"]["figure"] == 196
    assert stats["peak_rss_bytes"] < 600_000_000
