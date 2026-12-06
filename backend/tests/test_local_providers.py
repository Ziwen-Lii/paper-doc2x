import json
import os
from pathlib import Path
import sys
from textwrap import dedent

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from backend.app.providers.base import ProviderError
from backend.app.providers.cli_common import JsonLineSession, SessionSlot, open_process, run_cli
from backend.app.providers.codex_adapter import app_server_refusal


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
