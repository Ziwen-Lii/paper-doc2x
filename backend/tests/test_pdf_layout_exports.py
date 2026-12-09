from pathlib import Path

import pymupdf as fitz

from backend.app.exporters.common import ExportSource
from backend.app.exporters.pdf_bilingual import export_interleaved, export_side_by_side
from backend.app.exporters.pdf_layout import export_layout
from backend.app.parser.pdf_pipeline import parse_pdf


def test_pdf_variants_keep_vectors_selectable_text_and_original_rotation(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("PAPER_DOC2X_CJK_FONT", raising=False)
    source_path = tmp_path / "original.pdf"
    with fitz.open() as document:
        page = document.new_page(width=595, height=842)
        page.insert_text((55, 125), "The original experiment measures $x^2$ in this paragraph.")
        page.insert_text((155, 325), "y = x + 1 (1)")
        page.draw_rect(fitz.Rect(60, 480, 140, 560), color=(0, 0.55, 0.5), width=2)
        document.new_page(width=595, height=842)
        document[0].set_rotation(90)
        document.save(source_path)

    pages = list(parse_pdf(source_path, tmp_path / "assets"))
    paragraph = next(block for block in pages[0]["blocks"] if block["source_text"].startswith("The original"))
    paragraph.update(status="translated", translated_md="这项实验测量 [[MATH_0]]。")
    source = ExportSource({}, source_path, [block for page in pages for block in page["blocks"]])
    paths = {name: tmp_path / f"{name}.pdf" for name in ("layout", "interleaved", "side")}
    for method, name in ((export_layout, "layout"), (export_interleaved, "interleaved"), (export_side_by_side, "side")):
        method(source, paths[name])
        assert paths[name].stat().st_size < 2_000_000

    with fitz.open(paths["layout"]) as compact:
        assert len(compact) == 2 and compact[0].rotation == 90
        assert compact[0].rect == fitz.Rect(0, 0, 842, 595)
        text = compact[0].get_text()
        assert "这项实验测量" in text and "x²" in text
        assert "The original experiment" not in text
        assert "y = x + 1 (1)" in text
        assert len(compact[0].get_drawings()) == 1

    with fitz.open(paths["interleaved"]) as alternating:
        assert len(alternating) == 4
        assert "The original experiment" in alternating[0].get_text()
        assert "这项实验测量" in alternating[1].get_text()
        assert alternating[0].rotation == alternating[1].rotation == 90

    with fitz.open(paths["side"]) as side, fitz.open(source_path) as original:
        assert len(side) == 2 and side[0].rect == fitz.Rect(0, 0, 1684, 595)
        left = fitz.Rect(0, 0, 842, 595)
        right = fitz.Rect(842, 0, 1684, 595)
        assert "The original experiment" in side[0].get_text(clip=left)
        assert "这项实验测量" in side[0].get_text(clip=right)
        # Comparing the image proves the orientation, not just the text order.
        assert side[0].get_pixmap(clip=left).samples == original[0].get_pixmap().samples


def test_hybrid_scan_translation_covers_baked_text_and_keeps_surrounding_image(tmp_path):
    path = tmp_path / "scanned.pdf"
    text_box = fitz.Rect(45, 80, 275, 110)
    chart_color = (0, 0.5, 0.5)

    with fitz.open() as artwork:
        sketch = artwork.new_page(width=320, height=400)
        sketch.draw_rect(text_box, fill=(0, 0, 0), color=None)
        sketch.draw_rect(fitz.Rect(30, 230, 120, 300), fill=chart_color, color=None)
        image = sketch.get_pixmap()
    with fitz.open() as scanned:
        page = scanned.new_page(width=320, height=400)
        page.insert_image(page.rect, pixmap=image)
        scanned.save(path)

    block = {
        "page_no": 1, "block_type": "paragraph", "bbox": tuple(text_box),
        "source_text": "Scanned paragraph", "translated_md": "扫描译文", "status": "translated",
    }
    target = tmp_path / "layout.pdf"
    export_layout(ExportSource({"parse_mode": "hybrid_ocr"}, path, [block]), target)

    with fitz.open(target) as output:
        assert "扫描译文" in output[0].get_text()
        pixels = output[0].get_pixmap()
        assert pixels.pixel(260, 100) == (255, 255, 255)
        assert pixels.pixel(50, 250) == image.pixel(50, 250)


def test_layout_pdf_renders_tex_macros_without_raw_dollars(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("PAPER_DOC2X_CJK_FONT", raising=False)
    source_path = tmp_path / "macros.pdf"
    with fitz.open() as document:
        page = document.new_page(width=595, height=842)
        page.insert_text((55, 125), "The gradient update remains valid.")
        document.save(source_path)

    pages = list(parse_pdf(source_path, tmp_path / "assets"))
    paragraph = next(block for block in pages[0]["blocks"] if block["source_text"].startswith("The gradient"))
    paragraph.update(
        status="translated",
        translated_md=r"梯度更新满足 [[MATH_0]] 且 [[MATH_1]]。",
        placeholders={"[[MATH_0]]": r"$g_{t}^{\top}(-\tilde{g}_{t}) \leq 0$", "[[MATH_1]]": r"$\nabla_{w} L_{t}(w)$"},
    )
    target = tmp_path / "macros_out.pdf"
    export_layout(ExportSource({}, source_path, [block for page in pages for block in page["blocks"]]), target)
    with fitz.open(target) as output:
        rendered = output[0].get_text()
        assert "梯度更新满足" in rendered
        assert "$" not in rendered
        assert r"\leq" not in rendered
        assert r"\nabla" not in rendered
