import asyncio

from httpx import ASGITransport, AsyncClient
import pymupdf
import pytest

from backend.app.main import app


def sample_pdf(pages: int) -> bytes:
    with pymupdf.open() as doc:
        for page_no in range(1, pages + 1):
            page = doc.new_page(width=600, height=800)
            page.insert_text((70, 150), f"The experiment on page {page_no} measures model accuracy.")
        return doc.tobytes()


@pytest.fixture
async def document_client(tmp_path, monkeypatch):
    monkeypatch.setenv("PAPER_DOC2X_DATA", str(tmp_path))
    async with app.router.lifespan_context(app), AsyncClient(
        transport=ASGITransport(app=app), base_url="http://127.0.0.1"
    ) as client:
        yield client


async def test_upload_stream_range_and_delete(document_client):
    source = sample_pdf(2)
    response = await document_client.post(
        "/api/docs/upload", files={"file": ("paper.pdf", source, "application/pdf")}
    )
    assert response.status_code == 202, response.text
    doc_id = response.json()["id"]
    async with asyncio.timeout(8):
        while True:
            document = (await document_client.get(f"/api/docs/{doc_id}")).json()
            if document["status"] in ("parsed", "parse_failed"):
                break
            await asyncio.sleep(0.01)
    assert document["status"] == "parsed", document
    assert document["parsed_pages"] == 2
    assert document["translatable_blocks"] >= 2
    assert document["translated_blocks"] == 0
    listed = (await document_client.get("/api/docs")).json()
    assert listed[0]["translatable_blocks"] == document["translatable_blocks"]

    page = (await document_client.get(f"/api/docs/{doc_id}/pages/2")).json()
    assert (page["width"], page["height"]) == (600, 800)
    assert any("page 2" in block["source_text"] for block in page["blocks"])
    pdf = await document_client.get(f"/api/docs/{doc_id}/pdf", headers={"Range": "bytes=0-7"})
    assert pdf.status_code == 206
    assert pdf.content == source[:8]

    database = app.state.database
    async with database.connect() as connection:
        assert (await connection.execute_fetchall("PRAGMA journal_mode"))[0][0] == "wal"
        assert (await connection.execute_fetchall("PRAGMA foreign_keys"))[0][0] == 1
    assert (await document_client.delete(f"/api/docs/{doc_id}")).status_code == 204
    assert not database.document_dir(doc_id).exists()
    async with database.connect() as connection:
        assert (await connection.execute_fetchall("SELECT count(*) FROM blocks"))[0][0] == 0


@pytest.mark.parametrize(("contents", "message"), [
    (b"Invalid", "Upload a readable, unencrypted PDF"),
    (sample_pdf(101), "Maximum supported length is 100 pages"),
])
async def test_reject_and_clean_up_invalid_pdf(document_client, contents, message):
    response = await document_client.post(
        "/api/docs/upload", files={"file": ("paper.pdf", contents, "application/pdf")}
    )
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == message
    assert not any(app.state.database.docs_dir.iterdir())
