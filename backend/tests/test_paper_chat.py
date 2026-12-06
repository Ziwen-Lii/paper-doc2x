import asyncio
import json

from backend.app.api import routes_chat
from backend.app.tools.qa_chat import CitationStream, retrieve
from backend.tests.test_document_api import document_client, sample_pdf


def test_retrieval_anchors_multilingual_and_explicit_pages():
    rows = [
        {"id": "p1", "page_no": 1, "block_type": "paragraph", "source_text": "Introduction to bird migration."},
        {"id": "p2", "page_no": 2, "block_type": "paragraph", "source_text": "Numbers denote results.", "translated_md": "复现实验验证材料强度。"},
        {"id": "p3", "page_no": 3, "block_type": "heading", "source_text": "Further reading and historical context."},
    ]
    assert retrieve(rows, "材料强度如何？")[0].block_id == "p2"
    assert retrieve(rows, "What is on page 3?")[0].page == 3


def test_stream_buffers_partial_page_references():
    filtered = CitationStream({2})
    assert filtered.feed("比较结果 [p.") == "比较结果 "
    assert filtered.feed("2] [p.99] [ p. 0") == "[p.2]  "
    assert filtered.feed("2]") == "[p.2]"
    assert filtered.found == {2}


async def test_chat_stream_validates_citations_and_uses_saved_credentials(document_client, monkeypatch):
    class Stub:
        async def stream_chat(self, messages, context):
            assert messages[-1]["role"] == "user"
            assert "[p.2]" in context
            yield "准确率见 [p."
            yield "2]。"
            yield " [p.99]"

        async def aclose(self):
            closed.append(True)

    closed = []
    upload = await document_client.post(
        "/api/docs/upload", files={"file": ("evidence.pdf", sample_pdf(2), "application/pdf")},
    )
    doc_id = upload.json()["id"]
    async with asyncio.timeout(8):
        while True:
            doc = (await document_client.get(f"/api/docs/{doc_id}")).json()
            if doc["status"] == "parsed":
                break
            await asyncio.sleep(0.02)
    created = await document_client.post("/api/providers", json={
        "kind": "openai_compat", "name": "Fixture", "config": {"model": "unit-test", "api_key": "fixture-only-token"},
        "is_default": True,
    })
    assert created.status_code == 201
    assert "api_key" not in created.json()["config"]

    def provider(profile):
        assert profile["config"]["api_key"] == "fixture-only-token"
        return Stub()

    monkeypatch.setattr(routes_chat, "build_provider", provider)
    response = await document_client.post("/api/tools/chat", json={"doc_id": doc_id, "question": "What is on page 2?"})
    assert response.status_code == 200
    parsed = {}
    for event in response.text.strip().split("\n\n"):
        kind, data = event.split("\n", 1)
        parsed.setdefault(kind.removeprefix("event: "), []).append(json.loads(data.removeprefix("data: ")))
    assert "[p.99]" not in response.text
    assert "fixture-only-token" not in response.text
    assert "[p.2]" in "".join(item["text"] for item in parsed["chunk"])
    assert parsed["done"][0]["citations"][0]["page"] == 2
    assert parsed["done"][0]["citations"][0]["block_id"]
    assert closed == [True]
