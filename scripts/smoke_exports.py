"""Exercise every export with a local academic fixture and bilingual test text."""

import argparse
import asyncio
from io import BytesIO
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from urllib.parse import unquote
from zipfile import ZipFile

from docx import Document
from httpx import ASGITransport, AsyncClient
from openpyxl import load_workbook
import pymupdf

from backend.app.api.routes_exports import FORMAT_INFO
from backend.app.main import app
from backend.tests.pdf_fixture import make_academic_pdf
from scripts.smoke_translation import TOKEN, await_result, checked

TRANSLATIONS = {
    "A Synthetic Study": "学术文档结构与阅读顺序的合成研究",
    "Left column opens": "左栏首先介绍实验设置。文中使用行内公式 [[MATH_0]]，并保留原文引文 [[CITE_0]]。",
    "Another left-column": "左栏的第二段说明固定条件下的测量方法，请参阅 [[CITE_0]]。",
    "Right column summarizes": "右栏汇总该实验设置的证据。各项分析结果一致。",
    "Another right-column": "右栏的第二段比较采用相同受控流程的不同样本。",
    "The final sentence": "第一页的末句延续",
    "across the next page": "到下一页，并保留原意。",
    "The controlled measurement": "本节以受控测量结果收尾。",
    "Table 1:": "表 1　评估分数的定性比较。",
    "Figure 1:": "图 1　试件的位图视图。",
    "Figure 2:": "图 2　测量结果的矢量视图。",
    "Appendix A": "附录 A",
    "This appendix": "本附录恢复正文的阅读与翻译。",
}
CJK = re.compile(r"[\u3400-\u9fff]")


async def prepare(client: AsyncClient, path: Path):
    with path.open("rb") as handle:
        result = checked(await client.post("/api/docs/upload", files={
            "file": ("学术论文版式测试.pdf", handle, "application/pdf"),
        }))
    address = f"/api/docs/{result['id']}"
    document = await await_result(client, address, {"parsing", "uploaded"}, 20)
    assert document["status"] == "parsed", document
    for index in range(1, document["page_count"] + 1):
        page = checked(await client.get(f"{address}/pages/{index}"))
        for block in page["blocks"]:
            if block["status"] == "skipped":
                continue
            text = " ".join(block["source_text"].split())
            destination = next((output for prefix, output in TRANSLATIONS.items() if text.startswith(prefix)), "")
            if destination:
                assert TOKEN.findall(destination) == TOKEN.findall(block["source_md"]), block
                edited = await client.patch(f"/api/blocks/{block['id']}", json={"translated_md": destination})
                checked(edited)
    return address, document


def verify_pdf(content: bytes, format: str, num_pages: int):
    with pymupdf.open(stream=content, filetype="pdf") as pdf:
        assert len(pdf) > 0
        assert any(CJK.search(page.get_text()) for page in pdf), format
        first = pdf[0].rect
        if format == "pdf_interleaved":
            assert len(pdf) == 2 * num_pages
        if format == "pdf_sidebyside":
            assert len(pdf) == num_pages and first.width > first.height
        if format == "pdf_xelatex":
            assert abs(first.width - 595.28) < 2 and abs(first.height - 841.89) < 2
            text = " ".join(page.get_text() for page in pdf)
            assert "Synthetic Study" in text and "附录" in text


def verify_archive(content: bytes, format: str, temp: Path):
    with ZipFile(BytesIO(content)) as archive:
        assert archive.testzip() is None
        files = archive.namelist()
        assert any(name.startswith("images/") and name.lower().endswith(".png") for name in files)
        if format == "markdown_zip":
            name = next(name for name in files if name.endswith(".md"))
            text = archive.read(name).decode()
            assert "Synthetic Study" in text and CJK.search(text) and "$x^2$" in text
        else:
            from backend.app.exporters.latex_zip import _compile

            target = (temp / "tex").resolve()
            target.mkdir()
            for name in files:
                assert (target / name).resolve().is_relative_to(target)
            archive.extractall(target)
            if not _compile(target):
                raise RuntimeError("XeLaTeX could not compile the exported main.tex.")
            verify_pdf((target / "main.pdf").read_bytes(), "pdf_xelatex", 0)


def verify_docx(content: bytes):
    document = Document(BytesIO(content))
    assert document.tables and document.inline_shapes
    text = " ".join(p.text for p in document.paragraphs)
    assert "Synthetic Study" in text and CJK.search(text)
    assert "<m:oMath" in document.element.xml


def verify_xlsx(content: bytes):
    workbook = load_workbook(BytesIO(content), read_only=True)
    try:
        assert any("Table" in name for name in workbook.sheetnames)
        assert list(workbook[workbook.sheetnames[0]].values)[0][:3] == ("Method", "Score", "Count")
    finally:
        workbook.close()


async def demo(destination: Path | None):
    with TemporaryDirectory(prefix="paperdoc2x-exports-") as temporary:
        folder = Path(temporary)
        os.environ["PAPER_DOC2X_DATA"] = str(folder / "data")
        source_path = make_academic_pdf(folder / "academic.pdf", 4)
        async with app.router.lifespan_context(app), AsyncClient(
            transport=ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as client:
            address, doc = await prepare(client, source_path)
            for format, (_, media_type) in FORMAT_INFO.items():
                response = await client.post(address + "/export", json={"format": format})
                if response.is_error:
                    raise RuntimeError(f"{format}: {response.status_code} {response.text}")
                content = response.content
                assert response.headers["content-type"] == media_type
                if format.startswith("pdf"):
                    verify_pdf(content, format, doc["page_count"])
                if format.endswith("_zip"):
                    verify_archive(content, format, folder)
                if format == "docx":
                    verify_docx(content)
                if format == "xlsx":
                    verify_xlsx(content)
                if format == "pdf_xelatex":
                    assert "双语对照.pdf" in unquote(response.headers["content-disposition"])
                    if destination:
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        destination.write_bytes(content)
                print(format, len(content), "bytes verified", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--comparison-sample", type=Path)
    args = parser.parse_args()
    asyncio.run(demo(args.comparison_sample))
