import json
from pathlib import Path
import sys

import httpx
import pytest

from backend.app.providers.api_anthropic import AnthropicProvider
from backend.app.providers.api_gemini import GeminiProvider
from backend.app.providers.api_openai import OpenAICompatibleProvider
from backend.app.providers.base import BatchContext, ProviderError, TranslateItem
from backend.app.providers.mcp_client import GenericMcpProvider


RESULT = {"translations": [{"id": "sample", "zh": "保留 [[MATH_0]]。"}]}
ITEMS = [TranslateItem(id="sample", type="paragraph", text="Preserve [[MATH_0]].")]


async def mock_transport(provider, callback):
    headers = dict(provider._client.headers)
    await provider.aclose()
    provider._client = httpx.AsyncClient(transport=httpx.MockTransport(callback), headers=headers)


async def test_openai_compatible_retries_429_and_falls_back_without_json_mode():
    requests = []

    def mock(request):
        assert request.url == "http://local-model.invalid/v1/chat/completions"
        payload = json.loads(request.content)
        requests.append(payload)
        if len(requests) == 1:
            return httpx.Response(429, json={"error": "rate limit"}, headers={"Retry-After": "0"})
        if len(requests) == 2:
            assert payload["response_format"] == {"type": "json_object"}
            return httpx.Response(400, json={"error": "response_format unsupported"})
        assert "response_format" not in payload
        assert "JSON" in payload["messages"][0]["content"]
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(RESULT)}}]})

    provider = OpenAICompatibleProvider({"base_url": "http://local-model.invalid", "model": "dummy"})
    await mock_transport(provider, mock)
    try:
        response = await provider.translate_batch(ITEMS, BatchContext())
        assert [item.model_dump() for item in response] == RESULT["translations"]
        assert len(requests) == 3
    finally:
        await provider.aclose()


@pytest.mark.parametrize("provider_class,vendor", (
    (AnthropicProvider, "anthropic"),
    (GeminiProvider, "gemini"),
))
async def test_standard_adapters_json_schema_and_native_envelopes(provider_class, vendor):
    provider = provider_class({"api_key": "synthetic", "model": "dummy"})

    def mock(request):
        payload = json.loads(request.content)
        if vendor == "anthropic":
            assert request.url.path == "/v1/messages"
            assert request.headers["x-api-key"] == "synthetic"
            assert request.headers["anthropic-version"]
            assert payload["output_config"]["format"]["type"] == "json_schema"
            result = {"content": [{"type": "text", "text": json.dumps(RESULT)}]}
        else:
            assert request.url.path == "/v1beta/models/dummy:generateContent"
            assert request.headers["x-goog-api-key"] == "synthetic"
            assert payload["generationConfig"]["responseMimeType"] == "application/json"
            result = {"candidates": [{"content": {"parts": [{"text": json.dumps(RESULT)}]}}]}
        return httpx.Response(200, json=result)

    await mock_transport(provider, mock)
    try:
        translations = await provider.translate_batch(ITEMS, BatchContext())
        assert [item.model_dump() for item in translations] == RESULT["translations"]
    finally:
        await provider.aclose()


async def test_local_mcp_discovers_input_schema_and_calls_selected_tool(tmp_path: Path):
    server = tmp_path / "test_mcp_server.py"
    server.write_text(
        'from mcp.server.fastmcp import FastMCP\n'
        'server = FastMCP("Fixture tools")\n'
        '@server.tool()\n'
        'async def translate(prompt: str, settings: dict) -> dict:\n'
        '    assert "[[MATH_0]]" in prompt\n'
        '    assert settings["schema"]["type"] == "object"\n'
        '    assert settings["section"] == "Methods"\n'
        '    return {"translations": [{"id": "sample", "zh": "保留 [[MATH_0]]。"}]}\n'
        'server.run()\n',
        encoding="utf-8",
    )
    provider = GenericMcpProvider({
        "transport": "stdio",
        "command": sys.executable,
        "args": [str(server)],
        "tool": "translate",
        "timeout": 10,
        "field_map": {
            "prompt": "{{ prompt }}",
            "settings": {"schema": "{{json_schema}}", "section": "{{section}}"},
        },
    })
    health = await provider.healthcheck()
    assert health.ok
    tool = health.tools[0]
    assert tool["name"] == "translate"
    assert tool["inputSchema"]["properties"]["prompt"]["type"] == "string"
    response = await provider.translate_batch(ITEMS, BatchContext(section_path="Methods"))
    assert [item.model_dump() for item in response] == RESULT["translations"]


async def test_mcp_rejects_invalid_input_mapping_before_connecting():
    provider = GenericMcpProvider({"tool": "translate", "field_map": {"prompt": "{{misspelled}}"}})
    with pytest.raises(ProviderError, match="Unknown MCP template field misspelled"):
        await provider.translate_batch(ITEMS, BatchContext())
