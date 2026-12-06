import asyncio
from pathlib import Path
import re

import httpx
import pymupdf as fitz
import pytest

from backend.app.main import app
from backend.app.parser.ocr_optional import OCRLine, format_recognition, formula_latex
from backend.app.parser.pdf_pipeline import parse_pdf


REGION = [0.04, 0.16, 0.91, 0.44]


def make_vector_pdf() -> bytes:
    with fitz.open() as document:
        page = document.new_page(width=560, height=230)
        page.insert_text((35, 81), "ACADEMIC SCAN SAMPLE", fontsize=28, fontname="hebo")
        page.insert_text((35, 172), "Lower margin excluded", fontsize=20, fontname="helv")
        page.set_rotation(90)
        return document.tobytes()


def make_scan_png() -> bytes:
    with fitz.open(stream=make_vector_pdf(), filetype="pdf") as document:
        page = document[0]
        page.set_rotation(0)
        return page.get_pixmap(dpi=160).tobytes("png")


def make_formula_png() -> bytes:
    with fitz.open() as document:
        page = document.new_page(width=565, height=275)
        page.insert_text((45, 74), "x^2 + y^2 = 1", fontsize=28, fontname="cour")
        clip = fitz.Rect(22, 25, 515, 95)
        return page.get_pixmap(dpi=170, clip=clip).tobytes("png")


def test_math_and_table_text_formatting():
    assert formula_latex(r"\[x^2 + y₁ ≤ 10\]") == r"x^{2} + y_{1} \leq 10"
    lines = [
        OCRLine((10, 10, 58, 22), "Method"), OCRLine((112, 10, 150, 22), "Score"),
        OCRLine((10, 31, 63, 42), "Baseline"), OCRLine((115, 31, 142, 42), "0.72"),
        OCRLine((10, 52, 49, 65), "Variant"), OCRLine((115, 52, 144, 65), "0.85"),
    ]
    latex, markdown = format_recognition(lines, "table")
    assert not latex
    assert markdown == "| Method | Score |\n| --- | --- |\n| Baseline | 0.72 |\n| Variant | 0.85 |"


async def test_real_local_ocr_crop_on_rotated_pdf_and_uploaded_screenshot(tmp_path: Path, monkeypatch):
    pytest.importorskip("rapidocr_onnxruntime")
    monkeypatch.setenv("PAPER_DOC2X_DATA", str(tmp_path / "data"))
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1",
    ) as client:
        uploaded = await client.post("/api/docs/upload", files={
            "file": ("rotated.pdf", make_vector_pdf(), "application/pdf"),
        })
        assert uploaded.status_code == 202, uploaded.text
        doc_id = uploaded.json()["id"]
        rendered = await client.post("/api/tools/snip-ocr", json={
            "doc_id": doc_id, "page_no": 1, "normalized_bbox": REGION, "mode": "text",
        })
        assert rendered.status_code == 200, rendered.text
        result = rendered.json()
        assert re.findall(r"[A-Z]+", result["markdown"].upper()) == ["ACADEMIC", "SCAN", "SAMPLE"]
        assert "EXCLUDED" not in result["markdown"].upper()
        assert result["latex"] == result["translated_md"] == ""

        image = await client.post("/api/tools/snip-ocr", files={
            "file": ("screenshot.png", make_scan_png(), "image/png"),
        }, data={"mode": "text"})
        assert image.status_code == 200, image.text
        assert re.findall(r"[A-Z]+", image.json()["markdown"].upper())[:3] == ["ACADEMIC", "SCAN", "SAMPLE"]

        formula = await client.post("/api/tools/snip-ocr", files={
            "file": ("formula.png", make_formula_png(), "image/png"),
        }, data={"mode": "formula"})
        assert formula.status_code == 200, formula.text
        assert formula.json()["latex"].replace(" ", "") == "x^{2}+y^{2}=1"

        bad = await client.post("/api/tools/snip-ocr", json={
            "doc_id": doc_id, "page_no": 1, "normalized_bbox": [0.5, 0.5, 0.2, 0.8],
        })
        assert bad.status_code == 400


async def test_real_hybrid_ocr_recovers_image_only_pdf_page(tmp_path: Path):
    pytest.importorskip("rapidocr_onnxruntime")
    filename = tmp_path / "scan.pdf"
    with fitz.open() as document:
        page = document.new_page(width=560, height=230)
        page.insert_image(page.rect, stream=make_scan_png())
        document.save(filename)

    def parse(mode):
        return list(parse_pdf(filename, tmp_path / mode / "assets", mode))

    native = await asyncio.to_thread(parse, "fast_native")
    hybrid = await asyncio.to_thread(parse, "hybrid_ocr")
    assert not any(block["source_text"] for block in native[0]["blocks"])
    recognized = next(
        block for block in hybrid[0]["blocks"] if "ACADEMIC SCAN SAMPLE" in block["source_text"].upper()
    )
    assert recognized["status"] == "pending"
    x0, y0, x1, y1 = recognized["bbox"]
    assert 15 < x0 < x1 < 540 and 30 < y0 < y1 < 110
    assert not any(block["block_type"] == "figure" for block in hybrid[0]["blocks"])
