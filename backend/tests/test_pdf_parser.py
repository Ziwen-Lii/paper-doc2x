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


def test_booktabs_three_line_table_and_spurious_script_guard(tmp_path):
    pdf_path = tmp_path / "booktabs.pdf"
    with fitz.open() as pdf:
        page = pdf.new_page(width=595, height=842)
        # Draw three horizontal booktabs rules with no vertical borders.
        for y in (120, 140, 188):
            page.draw_line((60, y), (460, y), width=0.8)
        page.insert_text((70, 134), "Method", fontsize=10)
        page.insert_text((260, 134), "Accuracy", fontsize=10)
        page.insert_text((70, 156), "Baseline", fontsize=10)
        page.insert_text((260, 156), "72.4", fontsize=10)
        page.insert_text((70, 176), "SSPE", fontsize=10)
        page.insert_text((260, 176), "88.1", fontsize=10)
        page.insert_text((60, 112), "Table 1: Three-line comparison.", fontsize=9)
        pdf.save(pdf_path)

    parsed = next(iter(parse_pdf(pdf_path, tmp_path / "assets")))
    tables = [b for b in parsed["blocks"] if b["block_type"] == "table"]
    assert len(tables) == 1
    assert tables[0]["table"] == [["Method", "Accuracy"], ["Baseline", "72.4"], ["SSPE", "88.1"]]

    from backend.app.parser.math_guard import extract_text, protect_inline

    # Body-sized prose word with spurious TEXT_FONT_SUPERSCRIPT flag must not become ^{For}.
    fake_lines = [{
        "spans": [
            {"text": "x", "size": 11.0, "font": "Times-Roman", "flags": 4, "origin": (10.0, 100.0), "bbox": (10, 90, 16, 102)},
            {"text": "2", "size": 7.5, "font": "Times-Roman", "flags": 5, "origin": (16.0, 96.0), "bbox": (16, 88, 20, 97)},
            {"text": ". ", "size": 11.0, "font": "Times-Roman", "flags": 4, "origin": (20.0, 100.0), "bbox": (20, 90, 24, 102)},
            {"text": "For", "size": 10.8, "font": "Times-Roman", "flags": 5, "origin": (26.0, 100.0), "bbox": (26, 90, 44, 102)},
            {"text": " each task.", "size": 11.0, "font": "Times-Roman", "flags": 4, "origin": (44.0, 100.0), "bbox": (44, 90, 96, 102)},
        ],
    }]
    text, fragments, _ = extract_text(fake_lines)
    md, placeholders = protect_inline(text, fragments)
    assert "For each task." in md
    assert list(placeholders.values()) == ["$x^{2}$"]


def test_centered_frontmatter_and_packed_section_headings(tmp_path):
    pdf_path = tmp_path / "aaai-layout.pdf"
    with fitz.open() as pdf:
        page = pdf.new_page(width=612, height=792)
        page.insert_text((110, 96), "Source-Level Unlearning for Language Agents", fontsize=15, fontname="hebo")
        page.insert_text((246, 144), "Anonymous submission", fontsize=11, fontname="hebo")
        # Left column: Abstract + packed heading above tight prose
        page.insert_text((150, 210), "Abstract", fontsize=11, fontname="hebo")
        page.insert_textbox(
            fitz.Rect(54, 224, 290, 320),
            "Memory agents retain traces across sessions that require consistent removal.",
            fontsize=10,
            fontname="helv",
        )
        page.insert_text((54, 344), "1 Introduction", fontsize=12, fontname="hebo")
        page.insert_textbox(
            fitz.Rect(54, 348, 290, 490),
            "Modern agents store conversations, derived summaries, retrieval indices, and profiles "
            "across tasks, so forgetting a source requires auditing downstream dependencies carefully.",
            fontsize=10,
            fontname="helv",
        )
        # Right column: vector diagram + caption + right-column prose
        page.draw_rect(fitz.Rect(324, 215, 554, 345))
        page.draw_line((326, 260), (552, 260), width=0.8)
        page.draw_line((326, 305), (552, 305), width=0.8)
        page.insert_text((340, 240), "Acquire\tVerify", fontsize=10, fontname="helv")
        page.insert_text((340, 285), "Revoke\tClean", fontsize=10, fontname="helv")
        page.insert_text((324, 362), "Figure 1: Memory lifecycle diagram.", fontsize=9, fontname="helv")
        page.insert_textbox(
            fitz.Rect(324, 376, 554, 480),
            "Derived views inherit provenance and require local counterfactual repair after revocation.",
            fontsize=10,
            fontname="helv",
        )
        pdf.save(pdf_path)

    parsed = next(iter(parse_pdf(pdf_path, tmp_path / "assets")))
    blocks = parsed["blocks"]
    abstract = next(b for b in blocks if b["source_text"] == "Abstract")
    intro = next(b for b in blocks if b["source_text"] == "1 Introduction")
    fig = next(b for b in blocks if b["block_type"] == "figure")
    fig_cap = next(b for b in blocks if b["source_text"].startswith("Figure 1:"))
    anon = next(b for b in blocks if "Anonymous submission" in b["source_text"])
    assert anon["block_type"] == "paragraph"
    assert abstract["col_idx"] == 0 and intro["col_idx"] == 0
    assert fig["col_idx"] == 1
    assert fig["order_idx"] > intro["order_idx"]
    assert fig_cap["caption_of"] == fig["id"]
    assert [b for b in blocks if b["block_type"] == "table"] == []


def test_algorithm_block_with_rules_not_table_and_nested_sprites_merge(tmp_path):
    pdf_path = tmp_path / "algo-fig.pdf"
    with fitz.open() as pdf:
        page = pdf.new_page(width=612, height=792)
        # Algorithm 1 surrounded by booktabs-like rules in left column
        for y in (60, 76, 172):
            page.draw_line((54, y), (290, y), width=0.8)
        page.insert_text((54, 71), "Algorithm 1: Local Reconstruction", fontsize=9.5, fontname="hebo")
        page.insert_textbox(
            fitz.Rect(54, 82, 290, 168),
            "Require: State M; revoked source F\n"
            "1: for all u in U do\n"
            "2: if valid(u) then retain(u)\n"
            "3: end for",
            fontsize=9,
            fontname="helv",
        )
        # Sparse chart grid with figure caption in right column
        for x in range(330, 550, 20):
            page.draw_line((x, 70), (x, 190), width=0.5)
        for y in range(70, 210, 20):
            page.draw_line((330, y), (530, y), width=0.5)
        page.insert_text((335, 185), "10", fontsize=8, fontname="helv")
        page.insert_text((324, 206), "Figure 2: Bar leakage plot.", fontsize=9, fontname="helv")
        pdf.save(pdf_path)

    parsed = next(iter(parse_pdf(pdf_path, tmp_path / "assets")))
    blocks = parsed["blocks"]
    assert [b for b in blocks if b["block_type"] == "table"] == []
    figs = [b for b in blocks if b["block_type"] == "figure"]
    assert len(figs) == 1
    algo = next(b for b in blocks if "1: for all u in U do" in b["source_text"])
    assert "\n" in algo["source_text"]



def test_four_vector_panels_with_one_caption_emit_one_figure_in_both_parsers(tmp_path):
    from backend.app.parser.vision_parser import _build_vision_blocks

    source = tmp_path / "panel-chart.pdf"
    caption = (
        "Figure 1: A side-by-side comparison across all four experimental conditions "
        "with a single common legend."
    )
    with fitz.open() as document:
        page = document.new_page(width=595, height=842)
        page.insert_text(
            (55, 110), "The four independent evaluation settings use shared metrics and axes.", fontsize=10,
        )
        for index, left in enumerate((65, 155, 245, 335)):
            page.insert_text((left + 6, 201), f"Panel {index + 1}", fontsize=8, fontname="hebo")
            page.draw_polyline(
                [(left, 260), (left + 5, 210), (left + 59, 250)],
                color=(0.1, 0.44, 0.52), width=1,
            )
        page.insert_text((55, 295), caption, fontsize=10)
        document.save(source)

    page = list(parse_pdf(source, tmp_path / "assets"))[0]
    figures = [block for block in page["blocks"] if block["block_type"] == "figure"]
    assert len(figures) == 1
    figure = figures[0]
    assert figure["bbox"][0] <= 65 and figure["bbox"][2] >= 394
    with fitz.open(source) as pdf:
        labels = pdf[0].get_text(clip=fitz.Rect(figure["bbox"]))
        assert all(f"Panel {index}" in labels for index in range(1, 5))
    parsed_caption = next(block for block in page["blocks"] if block["block_type"] == "caption")
    assert parsed_caption["caption_of"] == figure["id"]
    assert parsed_caption["order_idx"] == figure["order_idx"] + 1

    vision = _build_vision_blocks(
        [{"type": "caption", "markdown": caption}],
        1, page["width"], page["height"], page["blocks"],
    )
    assert [block["block_type"] for block in vision] == ["figure", "caption"]
    assert vision[-1]["caption_of"] == vision[0]["id"]


def test_neighbors_with_distinct_captions_are_not_grouped_as_panels():
    from backend.app.parser.table_figure import _consolidate_figures

    plots = [fitz.Rect(60, 210, 119, 260), fitz.Rect(149, 210, 208, 260)]
    captions = [
        ("figure", fitz.Rect(52, 285, 127, 299)),
        ("figure", fitz.Rect(142, 285, 221, 299)),
    ]
    assert _consolidate_figures(plots, [], captions, []) == plots
