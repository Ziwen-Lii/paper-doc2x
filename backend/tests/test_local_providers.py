import json
import os
from pathlib import Path
import sys
from contextlib import asynccontextmanager
from textwrap import dedent

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from backend.app.providers.base import ProviderError
from backend.app.providers.cli_common import JsonLineSession, SessionSlot, open_process, run_cli
from backend.app.providers.codex_adapter import CodexAppServerProvider, app_server_refusal


def test_session_rotates_on_tenth_batch_and_section_change():
    slot = SessionSlot(session_id="first", section="Methods", batches=9)
    assert not slot.needs_rotation("Methods")
    assert slot.needs_rotation("Results")
    slot.batches += 1
    assert slot.needs_rotation("Methods")


async def test_timed_out_cli_is_reaped(tmp_path):
    pid_file = tmp_path / "pid"
    command = (
        sys.executable,
        "-c",
        "import os, pathlib, sys, time; pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(30)",
        str(pid_file),
    )
    with pytest.raises(ProviderError, match="timed out"):
        await run_cli(command, cwd=tmp_path, timeout=1)
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)


async def test_app_server_approval_declined_before_client_result(tmp_path):
    fake = dedent("""
        import json, sys
        def send(data):
            print(json.dumps(data), flush=True)

        request = json.loads(sys.stdin.readline())
        send({"id": 71, "method": "item/commandExecution/requestApproval", "params": {}})
        refusal = json.loads(sys.stdin.readline())
        send({"id": request["id"], "result": refusal["result"]})
    """)
    async with open_process((sys.executable, "-c", fake), cwd=tmp_path) as process:
        client = JsonLineSession(process, versioned=False, deny=app_server_refusal)
        assert await client.request("initialize", {}) == {"decision": "decline"}


async def test_codex_luna_passes_medium_effort_and_fast_tier(tmp_path, monkeypatch):
    calls = []
    events = []

    class FakeRpc:
        def clear_pending(self):
            events.clear()

        async def request(self, method, params, **kwargs):
            calls.append((method, params))
            if method == "thread/start":
                return {
                    "thread": {"id": "test-thread", "ephemeral": True},
                    "approvalPolicy": "never", "sandbox": {"type": "readOnly", "networkAccess": False},
                    "model": "gpt-6-luna", "serviceTier": "priority",
                }
            if method == "thread/unsubscribe":
                return {}
            assert method == "turn/start"
            events.extend([
                {"method": "item/completed", "params": {
                    "threadId": "test-thread", "turnId": "test-turn",
                    "item": {"type": "agentMessage", "phase": "final_answer", "text": "ok"},
                }},
                {"method": "turn/completed", "params": {
                    "threadId": "test-thread", "turn": {"id": "test-turn", "status": "completed"},
                }},
            ])
            return {"turn": {"id": "test-turn"}}

        async def event(self):
            return events.pop(0)

    @asynccontextmanager
    async def connect():
        yield FakeRpc(), tmp_path

    provider = CodexAppServerProvider({
        "model": "gpt-6-luna", "reasoning_effort": "medium", "service_tier": "priority",
    })
    monkeypatch.setattr(provider, "_connect", connect)
    try:
        assert await provider.generate("Test translation") == "ok"
        assert await provider.vision_ocr(tmp_path / "page.png", "page") == "ok"
    finally:
        await provider.aclose()
    threads = [params for method, params in calls if method == "thread/start"]
    turns = [params for method, params in calls if method == "turn/start"]
    assert len(threads) == len(turns) == 2
    assert all(t["model"] == "gpt-6-luna" and t["serviceTier"] == "priority" for t in threads)
    assert all(t["allowProviderModelFallback"] is False for t in threads)
    assert all(t["config"]["model_reasoning_effort"] == "medium" for t in threads)
    assert all(t["effort"] == "medium" for t in turns)
    assert turns[1]["input"][1]["type"] == "localImage"


async def test_agy_bridge_maps_translation_custom_and_plain_schemas(tmp_path):
    fake = tmp_path / "agy"
    fake.write_text(f"#!{sys.executable}\n" + dedent("""
        import json, pathlib, sys

        assert sys.argv[sys.argv.index("--mode") + 1] == "plan"
        assert "--sandbox" in sys.argv
        prompt = json.loads(sys.stdin.readline())["message"]["content"]
        assert prompt not in sys.argv
        result = {"status": "SUCCESS", "response": "unstructured duplicate"}
        if "--json-schema" in sys.argv:
            path = pathlib.Path(sys.argv[sys.argv.index("--json-schema") + 1])
            schema = json.loads(path.read_text())
            if "translations" in schema["properties"]:
                result["structured_output"] = {"translations": [{"id": "intro", "zh": "测试 [[MATH_0]]"}]}
            else:
                result["structured_output"] = {"paper_brief": "测试", "glossary": {}}
        else:
            result["response"] = "正文 [p.1]"
        print(json.dumps({"event": "result", "result": result}))
    """))
    fake.chmod(0o700)
    root = Path(__file__).resolve().parents[2]
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "bridges.agy_mcp_bridge"], cwd=root,
        env={"PAPER_DOC2X_AGY_BINARY": str(fake)},
    )
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()
        tools = await client.list_tools()
        assert {tool.name for tool in tools.tools} == {"translate_academic_batch", "paper_qa"}
        translation = await client.call_tool("translate_academic_batch", {
            "items_json": json.dumps([{"id": "intro", "type": "paragraph", "text": "Test [[MATH_0]]"}]),
        })
        assert json.loads(translation.structuredContent["result"])["translations"][0]["zh"] == "测试 [[MATH_0]]"
        glossary = await client.call_tool("translate_academic_batch", {
            "prompt": "Prepare the glossary",
            "output_schema": {"type": "object", "properties": {"paper_brief": {}, "glossary": {}}},
        })
        assert json.loads(glossary.structuredContent["result"]) == {"paper_brief": "测试", "glossary": {}}
        answer = await client.call_tool("translate_academic_batch", {"prompt": "Answer from the excerpts", "output_schema": {}})
        assert answer.structuredContent["result"] == "正文 [p.1]"
        qa = await client.call_tool("paper_qa", {"question": "Where?", "excerpts_json": '["[p.1] Evidence"]'})
        assert qa.structuredContent["result"] == "正文 [p.1]"
