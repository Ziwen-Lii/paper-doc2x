from io import BytesIO
from zipfile import ZipFile

from httpx import ASGITransport, AsyncClient
import pymupdf
import pytest

from backend.app.main import app
from backend.tests.test_document_api import sample_pdf


@pytest.fixture
async def toolbox_client(tmp_path, monkeypatch):
    monkeypatch.setenv("PAPER_DOC2X_DATA", str(tmp_path))
    async with app.router.lifespan_context(app), AsyncClient(
        transport=ASGITransport(app=app), base_url="http://127.0.0.1"
    ) as client:
        yield client


async def upload(client, name, num_pages):
    response = await client.post("/api/docs/upload", files={
        "file": (name, sample_pdf(num_pages), "application/pdf"),
    })
    response.raise_for_status()
    return response.json()["id"]


async def test_toolbox_extract_reorders_and_rejects_out_of_range(toolbox_client):
    doc_id = await upload(toolbox_client, "article.pdf", 3)
    result = await toolbox_client.post("/api/tools/pdf/extract", json={"doc_id": doc_id, "pages": [3, 1]})
    result.raise_for_status()
    with pymupdf.open(stream=result.content, filetype="pdf") as pdf:
        assert len(pdf) == 2
        assert "page 3" in pdf[0].get_text()
        assert "page 1" in pdf[1].get_text()
    bad = await toolbox_client.post("/api/tools/pdf/extract", json={"doc_id": doc_id, "pages": [4]})
    assert bad.status_code == 400


async def test_toolbox_split_and_merge_valid_pdfs(toolbox_client):
    first = await upload(toolbox_client, "first.pdf", 2)
    second = await upload(toolbox_client, "second.pdf", 3)
    split = await toolbox_client.post("/api/tools/pdf/split", json={"doc_id": second, "ranges": [[1, 2], [3, 3]]})
    split.raise_for_status()
    with ZipFile(BytesIO(split.content)) as archive:
        assert archive.testzip() is None
        counts = []
        for name in archive.namelist():
            with pymupdf.open(stream=archive.read(name), filetype="pdf") as pdf:
                counts.append(len(pdf))
        assert counts == [2, 1]

    merged = await toolbox_client.post("/api/tools/pdf/merge", json={"doc_ids": [first, second]})
    merged.raise_for_status()
    with pymupdf.open(stream=merged.content, filetype="pdf") as pdf:
        assert len(pdf) == 5
        assert "page 2" in pdf[1].get_text()
        assert "page 1" in pdf[2].get_text()


async def test_toolbox_direct_upload_extract_split_merge(toolbox_client):
    doc_a = sample_pdf(3)
    doc_b = sample_pdf(2)
    extracted = await toolbox_client.post(
        "/api/tools/pdf/direct-extract",
        files={"file": ("direct.pdf", doc_a, "application/pdf")},
        data={"pages": "3, 1-2"},
    )
    extracted.raise_for_status()
    with pymupdf.open(stream=extracted.content, filetype="pdf") as pdf:
        assert len(pdf) == 3
        assert "page 3" in pdf[0].get_text()

    split = await toolbox_client.post(
        "/api/tools/pdf/direct-split",
        files={"file": ("direct.pdf", doc_a, "application/pdf")},
        data={"ranges": "1-2, 3"},
    )
    split.raise_for_status()
    with ZipFile(BytesIO(split.content)) as archive:
        assert len(archive.namelist()) == 2

    merged = await toolbox_client.post(
        "/api/tools/pdf/direct-merge",
        files=[("files", ("a.pdf", doc_a, "application/pdf")), ("files", ("b.pdf", doc_b, "application/pdf"))],
    )
    merged.raise_for_status()
    with pymupdf.open(stream=merged.content, filetype="pdf") as pdf:
        assert len(pdf) == 5
