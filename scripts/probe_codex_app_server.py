#!/usr/bin/env python3
"""Verify the locally installed Codex App Server with one synthetic translation."""

import argparse
from collections import deque
import json
import os
from pathlib import Path
import selectors
import shutil
import subprocess
from tempfile import TemporaryDirectory
import time

from probe_local_agents import (
    CLIENT, CODEX_GUARDS, PROMPT, SCHEMA, codex_environment, launch,
    parse_json, redact, run, translation_ok,
)


class AppServer:
    def __init__(self, process, timeout):
        self.process = process
        self.timeout = timeout
        self.buffer = b""
        self.events = deque()
        self.denied_requests = []

    def send(self, message):
        self.process.stdin.write(json.dumps(message).encode() + b"\n")
        self.process.stdin.flush()

    def receive(self, deadline):
        with selectors.DefaultSelector() as selector:
            selector.register(self.process.stdout, selectors.EVENT_READ)
            while b"\n" not in self.buffer:
                if not selector.select(max(0, deadline - time.monotonic())):
                    raise TimeoutError("No complete App Server message before the deadline")
                chunk = os.read(self.process.stdout.fileno(), 65536)
                if not chunk:
                    raise RuntimeError("App Server closed stdout")
                self.buffer += chunk
                if len(self.buffer) > 2 * 1024 * 1024:
                    raise RuntimeError("App Server message exceeded 2 MiB")
        line, self.buffer = self.buffer.split(b"\n", 1)
        return json.loads(line)

    def next_server_message(self, deadline):
        while time.monotonic() < deadline:
            message = self.receive(deadline)
            if "method" in message and "id" in message:
                self.denied_requests.append(message["method"])
                self.send({"id": message["id"], "error": {"code": -32000, "message": "Probe rejects server requests"}})
                continue
            return message
        raise TimeoutError("Timed out while declining App Server requests")

    def request(self, identifier, method, **params):
        self.send({"id": identifier, "method": method, "params": params})
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            message = self.next_server_message(deadline)
            if "method" in message:
                self.events.append(message)
            elif message.get("id") == identifier:
                if "error" in message:
                    raise RuntimeError(f"{method} returned RPC error code {message['error'].get('code')}")
                return message["result"]
        raise TimeoutError(f"{method} did not return a result")

    def wait_for_turn(self, thread_id, turn_id):
        deadline = time.monotonic() + self.timeout
        event_names = set()
        final_item = None
        while time.monotonic() < deadline:
            message = self.events.popleft() if self.events else self.next_server_message(deadline)
            method, params = message.get("method"), message.get("params", {})
            if method:
                event_names.add(method)
            if method == "item/completed" and params.get("threadId") == thread_id and params.get("turnId") == turn_id:
                item = params["item"]
                if item.get("type") == "agentMessage" and item.get("phase") in {None, "final_answer"}:
                    final_item = params
            if method == "turn/completed" and params.get("threadId") == thread_id and params["turn"]["id"] == turn_id:
                return final_item, params, sorted(event_names)
        raise TimeoutError("No terminal turn/completed notification")


def probe(binary, model, timeout, live):
    with TemporaryDirectory(prefix="paper-doc2x-app-server-") as temporary:
        root = Path(temporary)
        workspace, codex_home, schemas = (root / name for name in ("workspace", "codex", "schemas"))
        workspace.mkdir()
        codex_home.mkdir()
        status, _, _ = run([binary, "app-server", "generate-json-schema", "--out", str(schemas), "--experimental"], root, 15)
        if status:
            raise RuntimeError(f"Local schema generator exited with status {status}")
        generated = {
            name: json.loads((schemas / "v2" / f"{name}.json").read_text())
            for name in ("ThreadStartParams", "TurnStartParams", "ItemCompletedNotification", "TurnCompletedNotification")
        }
        thread_fields = generated["ThreadStartParams"]["properties"]
        turn_fields = generated["TurnStartParams"]["properties"]
        if not ({"ephemeral", "sandbox", "approvalPolicy", "model"} <= thread_fields.keys()
                and {"threadId", "outputSchema", "input", "effort", "sandboxPolicy"} <= turn_fields.keys()):
            raise RuntimeError("Generated local schema is missing a required probe field")
        status, version, _ = run([binary, "--version"], root, 10)
        report = {
            "version": version.strip() if status == 0 else None,
            "generatedSchemaFields": {name: sorted(schema["properties"]) for name, schema in generated.items()},
        }
        existing_home = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
        auth_file = existing_home / "auth.json"
        if live and auth_file.is_file():
            (codex_home / "auth.json").symlink_to(auth_file)
        env = codex_environment(root) if live else os.environ.copy()
        env["CODEX_HOME"] = str(codex_home)
        command = [
            binary, "app-server", "--listen", "stdio://", *CODEX_GUARDS,
            "-c", "features.respect_system_proxy=true",
        ]
        with launch(command, workspace, env=env, stderr=subprocess.DEVNULL) as process:
            server = AppServer(process, timeout)
            report["initialize"] = server.request(1, "initialize", clientInfo=CLIENT, capabilities={"experimentalApi": True})
            server.send({"method": "initialized"})
            if not live:
                return redact(report)
            thread = server.request(
                2, "thread/start", cwd=str(workspace), model=model, sandbox="read-only",
                approvalPolicy="never", ephemeral=True,
                developerInstructions="Perform this isolated translation as a text-only task. Do not call tools.",
            )
            thread_id = thread["thread"]["id"]
            report["threadStart"] = {
                "thread": {key: thread["thread"][key] for key in ("ephemeral", "status", "path") if key in thread["thread"]},
                "sandbox": thread["sandbox"], "approvalPolicy": thread["approvalPolicy"], "model": thread["model"],
            }
            if thread["thread"].get("ephemeral") is not True or thread["sandbox"].get("type") != "readOnly" or thread["approvalPolicy"] != "never":
                raise RuntimeError("Thread did not confirm ephemeral, read-only, no approvals")
            turn = server.request(
                3, "turn/start", threadId=thread_id,
                input=[{"type": "text", "text": PROMPT}], outputSchema=SCHEMA,
                effort="low", approvalPolicy="never",
                sandboxPolicy={"type": "readOnly", "networkAccess": False},
            )
            turn_id = turn["turn"]["id"]
            report["turnStart"] = {
                "turn": {
                    key: "<redacted>" if key in {"id", "rootTurnId"} and value else value
                    for key, value in turn["turn"].items()
                },
            }
            item, terminal, events = server.wait_for_turn(thread_id, turn_id)
            if item:
                report["itemCompleted"] = {**item, "turnId": "<redacted>", "item": {**item["item"], "id": "<redacted>"}}
            report["turnCompleted"] = {
                **terminal,
                "turn": {"id": "<redacted>", "status": terminal["turn"]["status"], "itemCount": len(terminal["turn"].get("items", []))},
            }
            report["notificationMethods"] = events
            report["rejectedRequests"] = server.denied_requests
            report["liveTranslationVerified"] = (
                terminal["turn"]["status"] == "completed"
                and item is not None
                and translation_ok(parse_json(item["item"]["text"]))
                and not server.denied_requests
            )
            return redact(report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", default=shutil.which("codex"))
    parser.add_argument("--model", default="gpt-6.2-sol")
    parser.add_argument("--timeout", type=int, default=60)
    parser.add_argument("--no-live", action="store_true")
    args = parser.parse_args()
    if not args.binary:
        parser.error("Codex binary not found")
    report = probe(args.binary, args.model, args.timeout, not args.no_live)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(not args.no_live and not report["liveTranslationVerified"])


if __name__ == "__main__":
    raise SystemExit(main())
