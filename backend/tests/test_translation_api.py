from httpx import ASGITransport, AsyncClient
import pytest

from backend.app.main import app
from scripts.smoke_translation import await_result, checked, fixture, mock_server, translate


@pytest.fixture
async def api_client(tmp_path, monkeypatch):
    monkeypatch.setenv("PAPER_DOC2X_DATA", str(tmp_path))
    async with app.router.lifespan_context(app), AsyncClient(
        transport=ASGITransport(app=app), base_url="http://127.0.0.1"
    ) as client:
        yield client


async def test_two_page_local_openai_translation(api_client):
    with mock_server() as url:
        result = await translate(api_client, "mock_openai", url)
    assert result["pages"] == result["translated_blocks"] == 2


async def test_provider_profiles_mask_keys_and_enforce_local_origin(api_client):
    profile = {
        "name": "Local service", "kind": "openai_compat", "is_default": True,
        "config": {"api_key": "fixture-key", "headers": {"x-api-key": "fixture-header"}, "model": "test"},
    }
    response = await api_client.post("/api/providers", json=profile, headers={"Origin": "https://example.invalid"})
    assert response.status_code == 403
    record = checked(await api_client.post("/api/providers", json=profile))
    assert record["config"] == {"headers": {}, "model": "test"}
    profile_id = record["id"]
    profile["config"] = {"model": "updated"}
    checked(await api_client.put(f"/api/providers/{profile_id}", json=profile))
    async with app.state.database.connect() as connection:
        row = (await connection.execute_fetchall("SELECT config_json FROM provider_profiles", ()))[0]
        assert "fixture-key" in row["config_json"] and "fixture-header" in row["config_json"]
    assert (await api_client.delete(f"/api/providers/{profile_id}")).status_code == 204


async def test_review_edits_protect_tokens_and_glossary_roundtrips(api_client):
    uploaded = checked(await api_client.post(
        "/api/docs/upload", files={"file": ("edit.pdf", fixture(), "application/pdf")}
    ))
    docs = f"/api/docs/{uploaded['id']}"
    await await_result(api_client, docs, {"uploaded", "parsing"}, 10)
    page = checked(await api_client.get(docs + "/pages/1"))
    block = next(item for item in page["blocks"] if item["placeholders"])
    path = f"/api/blocks/{block['id']}"
    invalid = await api_client.patch(path, json={"translated_md": "试验结果。"})
    assert invalid.status_code == 422
    translated = "试验使用 [[MATH_0]] 计算 [[CITE_0]]。"
    saved = checked(await api_client.patch(path, json={"translated_md": translated}))
    assert saved["status"] == "edited" and saved["translated_md"] == translated

    glossary = docs + "/glossary"
    new_term = {"source_term": "experiment", "target_term": "试验", "locked": True}
    checked(await api_client.post(glossary, json=new_term))
    exported = await api_client.get(glossary + "/export?format=csv")
    assert exported.status_code == 200
    assert "experiment,试验" in exported.text
    imported = checked(await api_client.post(glossary + "/import", files={
        "file": ("glossary.csv", exported.content, "text/csv")
    }))
    assert imported["imported"] == 1
    assert len(checked(await api_client.get(glossary))) == 1
