"""Run the two-page translation acceptance gate through the app's API."""

import argparse
import asyncio
from collections import Counter
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from tempfile import TemporaryDirectory
from threading import Thread
import re
import time

from httpx import ASGITransport, AsyncClient
import pymupdf

from backend.app.main import app

KINDS = ("mock_openai", "codex_app_server", "codex_exec", "agy_print", "agy_acp", "agy_mcp_bridge", "codex_mcp")
TOKEN = re.compile(r"\[\[(?:MATH|CITE)_\d+\]\]")
CJK = re.compile(r"[\u3400-\u9fff]")


def fixture() -> bytes:
    texts = (
        "The experiment uses the equation $x^2$ to measure the first value [1].",
        "The second trial reports a normalized value $y^2$ and checks the result [2].",
    )
    with pymupdf.open() as document:
        for text in texts:
            page = document.new_page()
            page.insert_text((60, 140), text, fontsize=11)
        return document.tobytes()


class MockTranslator(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, payload: dict):
        data = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.reply({"data": [{"id": "fixture-model"}]})

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        prompt = data["messages"][-1]["content"]
        items = next(json.loads(line) for line in prompt.splitlines() if line.startswith("{"))["items"]
        translations = [
            {"id": item["id"], "zh": "该试验报告了测量结果 " + " ".join(TOKEN.findall(item["text"])) + "。"}
            for item in items
        ]
        self.reply({"choices": [{"message": {"content": json.dumps({"translations": translations})}}]})


@contextmanager
def mock_server():
    with ThreadingHTTPServer(("127.0.0.1", 0), MockTranslator) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1"
        finally:
            server.shutdown()
            worker.join()


def provider_config(kind: str, mock_url: str) -> tuple[str, dict]:
    if kind == "mock_openai":
        return "openai_compat", {"base_url": mock_url, "model": "fixture-model"}
    if kind.startswith("agy"):
        return kind, {"model": "gemini-4-hydrogen-low"}
    if kind == "codex_mcp":
        return kind, {}
    return kind, {"model": "gpt-6.2-sol"}


def checked(response) -> dict:
    response.raise_for_status()
    return response.json()


async def await_result(client, url: str, live_states: set, max_seconds: int = 180) -> dict:
    async with asyncio.timeout(max_seconds):
        while True:
            value = checked(await client.get(url))
            if value["status"] not in live_states:
                return value
            await asyncio.sleep(0.2)


async def translate(client, kind: str, mock_url: str) -> dict:
    started = time.monotonic()
    real_kind, config = provider_config(kind, mock_url)
    profile = checked(await client.post("/api/providers", json={
        "kind": real_kind, "name": kind, "config": config, "concurrency_limit": 1,
    }))
    doc_id = checked(await client.post(
        "/api/docs/upload", files={"file": ("translation-gate.pdf", fixture(), "application/pdf")}
    ))["id"]
    doc = await await_result(client, f"/api/docs/{doc_id}", {"uploaded", "parsing"}, 20)
    if doc["status"] != "parsed" or doc["parsed_pages"] != 2:
        raise RuntimeError(f"Could not parse both test pages: {doc}")
    job_id = checked(await client.post(f"/api/docs/{doc_id}/jobs", json={
        "provider_id": profile["id"], "page_start": 1, "page_end": 2, "pre_analyze": False,
    }))["id"]
    job = await await_result(client, f"/api/jobs/{job_id}", {"queued", "running"})
    if job["status"] != "completed" or job["completed_blocks"] != 2 or job["failed_blocks"]:
        raise RuntimeError(f"Translation gate failed: {job}")
    for page_no in (1, 2):
        page = checked(await client.get(f"/api/docs/{doc_id}/pages/{page_no}"))
        found = [
            block for block in page["blocks"]
            if block["status"] == "translated" and block["provider_id"] == profile["id"]
            and CJK.search(block["translated_md"])
            and Counter(TOKEN.findall(block["source_md"])) == Counter(TOKEN.findall(block["translated_md"]))
            and len(block["placeholders"]) == 2
        ]
        if len(found) != 1:
            raise RuntimeError(f"Page {page_no} did not return validated Chinese with both original tokens.")
    return {"provider": kind, "pages": 2, "translated_blocks": 2, "seconds": round(time.monotonic() - started, 2)}


async def main(kinds: list[str]):
    with mock_server() as url:
        for kind in kinds:
            with TemporaryDirectory(prefix="paperdoc2x-smoke-") as data_dir:
                os.environ["PAPER_DOC2X_DATA"] = data_dir
                async with app.router.lifespan_context(app), AsyncClient(
                    transport=ASGITransport(app=app), base_url="http://127.0.0.1"
                ) as client:
                    print(json.dumps(await translate(client, kind, url)), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "providers", nargs="*", metavar="PROVIDER",
        help="Omit to test the mock API, current Codex and AGY MCP bridge.",
    )
    options = parser.parse_args()
    if invalid := set(options.providers) - set(KINDS):
        parser.error("Unknown provider: " + ", ".join(sorted(invalid)))
    asyncio.run(main(options.providers or ["mock_openai", "codex_app_server", "agy_mcp_bridge"]))
