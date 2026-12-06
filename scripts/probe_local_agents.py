#!/usr/bin/env python3
"""Capture installed Codex MCP/exec and Antigravity print/ACP contracts."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

ROOT = Path(__file__).resolve().parents[1]
CLIENT = {"name": "paper-doc2x-probe", "version": "0.1.0"}
PROMPT = (
    'Translate "The experiment measures [[MATH_0]]." into Simplified Chinese. '
    'Preserve [[MATH_0]] verbatim. Return only {"translations":[{"id":"probe","zh":"…"}]}. '
    "This is a self-contained text task. Do not use tools, open files, run commands, or browse."
)
SCHEMA = {
    "type": "object",
    "properties": {
        "translations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"id": {"type": "string"}, "zh": {"type": "string"}},
                "required": ["id", "zh"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["translations"],
    "additionalProperties": False,
}
AGY_SETTINGS = {
    "toolPermission": "strict",
    "allowNonWorkspaceAccess": False,
    "permissions": {
        "allow": [],
        "deny": [
            "command(*)", "unsandboxed(*)", "read_file(*)", "write_file(*)",
            "read_url(*)", "execute_url(*)", "mcp(*)",
        ],
    },
}
CODEX_GUARDS = [
    "-c", 'web_search="disabled"',
    "-c", "features.shell_tool=false",
    "-c", 'shell_environment_policy.inherit="none"',
]


def translation_ok(value):
    return (
        isinstance(value, dict)
        and isinstance(items := value.get("translations"), list)
        and len(items) == 1
        and isinstance(item := items[0], dict)
        and item.get("id") == "probe"
        and isinstance(zh := item.get("zh"), str)
        and zh.count("[[MATH_0]]") == 1
        and re.search(r"[\u3400-\u9fff]", zh) is not None
    )


def parse_json(value):
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return None


def redact(value):
    """Keep protocol field names and remove session identifiers and local paths."""
    if isinstance(value, dict):
        return {
            key: "<redacted>" if key in {"sessionId", "session_id", "thread_id", "threadId", "conversationId", "conversation_id"} else redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return list(map(redact, value))
    if isinstance(value, str):
        value = value.replace(str(Path.home()), "~")
        return re.sub(r"/(?:private/)?(?:var/folders|tmp)/[^\s\"]+", "<temporary-path>", value)
    return value


@contextmanager
def launch(command, cwd, *, env=None, stderr=subprocess.PIPE):
    with subprocess.Popen(
        command, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=stderr, start_new_session=True,
    ) as process:
        try:
            yield process
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=2)


def run(command, cwd, timeout, text="", env=None):
    with launch(command, cwd, env=env) as process:
        try:
            stdout, stderr = process.communicate(text.encode(), timeout=timeout)
            return process.returncode, stdout.decode(errors="replace"), stderr.decode(errors="replace")
        except subprocess.TimeoutExpired as exc:
            return (
                124,
                (exc.stdout or b"").decode(errors="replace"),
                "timed out\n" + (exc.stderr or b"").decode(errors="replace"),
            )


def codex_environment(cwd):
    environment = os.environ.copy()
    if sys.platform != "darwin":
        return environment
    status, output, _ = run(["/usr/sbin/scutil", "--proxy"], cwd, 3)
    if status:
        return environment
    settings = {
        key.strip(): value.strip()
        for line in output.splitlines() if " : " in line
        for key, value in [line.split(" : ", 1)]
    }
    for scheme in ("HTTP", "HTTPS"):
        port = settings.get(scheme + "Port", "")
        host = settings.get(scheme + "Proxy", "")
        if settings.get(scheme + "Enable") == "1" and host and port.isdecimal():
            environment.setdefault(scheme + "_PROXY", f"http://{host}:{port}")
    return environment


def diagnostics(stderr):
    # Retain stable categories without printing authentication or debug output.
    stable = [
        "authentication required", "not logged in", "unknown variant",
        "permission denied", "rate limit", "quota", "invalid configuration",
        "unsupported", "timed out", "401 unauthorized", "403 forbidden",
        "unexpected end of stream", "failed to read prompt",
    ]
    return [marker for marker in stable if marker in stderr.lower()]


class JsonRpc:
    def __init__(self, process, timeout):
        self.process = process
        self.timeout = timeout
        self.buffer = b""
        self.next_id = 0

    def send(self, payload):
        self.process.stdin.write(json.dumps({"jsonrpc": "2.0", **payload}).encode() + b"\n")
        self.process.stdin.flush()

    def request(self, method, params, event=None):
        self.next_id += 1
        request_id = self.next_id
        self.send({"id": request_id, "method": method, "params": params})
        deadline = time.monotonic() + self.timeout
        with selectors.DefaultSelector() as read_ready:
            read_ready.register(self.process.stdout, selectors.EVENT_READ)
            while time.monotonic() < deadline:
                if b"\n" not in self.buffer:
                    if not read_ready.select(max(0, deadline - time.monotonic())):
                        break
                    chunk = os.read(self.process.stdout.fileno(), 65536)
                    if not chunk:
                        raise RuntimeError(f"{method}: stdio stream closed")
                    self.buffer += chunk
                    if len(self.buffer) > 2 * 1024 * 1024:
                        raise RuntimeError(f"{method}: response exceeded 2 MiB")
                    continue
                line, self.buffer = self.buffer.split(b"\n", 1)
                message = json.loads(line)
                if "method" in message:
                    if event:
                        event(message)
                    if "id" in message:
                        self.send(deny_request(message))
                elif message.get("id") == request_id:
                    return message.get("result", message.get("error"))
        raise TimeoutError(f"{method}: no response within {self.timeout:g} seconds")


def deny_request(message):
    if message["method"] == "session/request_permission":
        options = message.get("params", {}).get("options", [])
        reject = next((item for item in options if item.get("kind") == "reject_once"), None)
        outcome = {"outcome": "cancelled"} if reject is None else {
            "outcome": "selected", "optionId": reject["optionId"],
        }
        return {"id": message["id"], "result": {"outcome": outcome}}
    return {"id": message["id"], "error": {"code": -32601, "message": "Client tool unavailable"}}


def codex_mcp(binary, root, timeout, live, model):
    clean_home = root / "codex"
    clean_home.mkdir()
    if live:
        existing_home = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
        existing_auth = existing_home / "auth.json"
        if existing_auth.is_file():
            (clean_home / "auth.json").symlink_to(existing_auth)
    env = codex_environment(root) if live else os.environ.copy()
    env["CODEX_HOME"] = str(clean_home)
    command = [binary, "mcp-server", *CODEX_GUARDS, "-c", 'sandbox_mode="read-only"']
    with launch(command, root, env=env, stderr=subprocess.DEVNULL) as process:
        rpc = JsonRpc(process, timeout)
        initialize = rpc.request("initialize", {
            "protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": CLIENT,
        })
        rpc.send({"method": "notifications/initialized"})
        tool_list = rpc.request("tools/list", {})
        result = {"initialize": initialize, "tools/list": tool_list}
        tools = tool_list.get("tools", [])
        names = {tool["name"] for tool in tools if "inputSchema" in tool}
        result["contractVerified"] = {"codex", "codex-reply"} <= names
        if not live or not result["contractVerified"]:
            return result
        arguments = {
            "prompt": PROMPT,
            "sandbox": "read-only",
            "approval-policy": "never",
            "config": {"model_reasoning_effort": "low", "ephemeral": True},
            "cwd": str(root),
        }
        if model:
            arguments["model"] = model
        events = set()

        def on_event(message):
            if message.get("method") == "codex/event":
                kind = message.get("params", {}).get("msg", {}).get("type")
                if kind is not None:
                    events.add(kind)

        try:
            result["call"] = rpc.request("tools/call", {"name": "codex", "arguments": arguments}, on_event)
        except (RuntimeError, TimeoutError) as exc:
            return {
                **result, "liveError": str(exc), "events": sorted(events), "liveTranslationVerified": False,
            }
        result["events"] = sorted(events)
        call = result["call"]
        content = call.get("structuredContent", {}).get("content")
        if not content:
            content = next((item["text"] for item in call.get("content", []) if item.get("type") == "text"), "")
        result["liveTranslationVerified"] = not call.get("isError") and translation_ok(parse_json(content))
        return result


def codex_exec(binary, root, timeout, live, model):
    help_code, help_text, _ = run([binary, "exec", "--help"], root, timeout)
    flags = ["--sandbox", "--ephemeral", "--skip-git-repo-check", "--ignore-user-config", "--output-schema", "--json"]
    result = {"supportedFlags": [flag for flag in flags if flag in help_text]}
    result["contractVerified"] = help_code == 0 and len(result["supportedFlags"]) == len(flags)
    if not live or not result["contractVerified"]:
        return result
    schema = root / "schema.json"
    schema.write_text(json.dumps(SCHEMA))
    output = root / "last.json"
    command = [binary]
    _, top_level_help, _ = run([binary, "--help"], root, timeout)
    if "--no-daemon" in top_level_help:
        command.append("--no-daemon")
    command.extend([
        "-a", "never", "exec", "--sandbox", "read-only", "--ephemeral",
        "--skip-git-repo-check", "--ignore-user-config", "--ignore-rules", *CODEX_GUARDS,
        "-c", 'model_reasoning_effort="low"',
    ])
    if "--no-daemon" in top_level_help and sys.platform == "darwin":
        command.extend(["-c", "features.respect_system_proxy=true"])
    if model:
        command.extend(["--model", model])
    command.extend(["--output-schema", str(schema), "--json", "-o", str(output), "-"])
    code, stdout, stderr = run(command, root, timeout, PROMPT, env=codex_environment(root))
    events = [event for line in stdout.splitlines() if isinstance(event := parse_json(line), dict)]
    final = parse_json(output.read_text()) if output.is_file() else None
    result.update({
        "exitCode": code, "eventTypes": sorted({item.get("type", "") for item in events}),
        "agentMessage": next((item["item"] for item in reversed(events)
                             if item.get("item", {}).get("type") == "agent_message"), None),
        "finalMessageFile": final, "diagnostics": diagnostics(stderr + stdout),
        "liveTranslationVerified": code == 0 and translation_ok(final),
    })
    return result


def agy_print(binary, root, timeout, live, model):
    help_code, stdout, stderr = run([binary, "--help"], root, timeout)
    help_text = stdout + stderr
    flags = ["--print", "--input-format", "--output-format", "--json-schema",
             "--disable-slash-commands", "--settings", "--sandbox"]
    result = {"supportedFlags": [flag for flag in flags if flag in help_text]}
    result["contractVerified"] = help_code == 0 and len(result["supportedFlags"]) == len(flags)
    if not live or not result["contractVerified"]:
        return result
    schema = root / "schema.json"
    schema.write_text(json.dumps(SCHEMA))
    command = [
        binary, "--output-format", "json", "--json-schema", str(schema),
        "--mode", "plan", "--sandbox", "--disable-slash-commands", "--settings", json.dumps(AGY_SETTINGS),
        "--log-file", str(root / "cli.log"), "--print-timeout", f"{timeout - 1}s",
    ]
    if model:
        command.extend(["--model", model])
    command.extend(["-p", PROMPT])
    code, stdout, stderr = run(command, root, timeout)
    envelope = parse_json(stdout)
    result.update({
        "exitCode": code, "envelope": envelope, "diagnostics": diagnostics(stderr),
        "liveTranslationVerified": code == 0 and agy_envelope_ok(envelope),
    })
    streaming = command[:-2] + ["--input-format", "stream-json"]
    streaming[streaming.index("--output-format") + 1] = "stream-json"
    user_event = {"event": "user", "message": {"content": PROMPT}}
    code, stdout, stderr = run(streaming, root, timeout, json.dumps(user_event) + "\n")
    events = [event for line in stdout.splitlines() if isinstance(event := parse_json(line), dict)]
    terminal = next((item["result"] for item in reversed(events) if item.get("event") == "result"), None)
    result["stdinStream"] = {
        "exitCode": code, "eventTypes": sorted({item.get("event", "") for item in events}),
        "result": terminal, "diagnostics": diagnostics(stderr),
        "liveTranslationVerified": code == 0 and agy_envelope_ok(terminal),
    }
    return result


def agy_envelope_ok(envelope):
    return (
        isinstance(envelope, dict)
        and envelope.get("status") == "SUCCESS"
        and (translation_ok(envelope.get("structured_output")) or translation_ok(parse_json(envelope.get("response"))))
    )


def agy_acp(binary, root, timeout, live, model):
    command = [
        binary, "acp", "--sandbox", "--disable-telemetry", "--include-default-customizations=false",
        "--log-file", str(root / "acp.log"),
    ]
    with launch(command, root, stderr=subprocess.DEVNULL) as process:
        rpc = JsonRpc(process, timeout)
        initialize = rpc.request("initialize", {
            "protocolVersion": 1,
            "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False},
            "clientInfo": CLIENT,
        })
        session = rpc.request("session/new", {"cwd": str(root), "mcpServers": []})
        result = {
            "initialize": initialize,
            "session/new": session,
            "contractVerified": initialize.get("protocolVersion") == 1 and bool(
                session.get("sessionId") or isinstance(session.get("code"), int)
            ),
        }
        if not live or not session.get("sessionId"):
            return result
        session_id = session["sessionId"]
        modes = session.get("modes", {}).get("availableModes", [])
        if not any(mode["id"] == "plan" for mode in modes):
            result["liveTranslationVerified"] = False
            result["note"] = "The session did not advertise plan mode."
            return result
        mode = rpc.request("session/set_mode", {"sessionId": session_id, "modeId": "plan"})
        result["session/set_mode"] = mode
        if "code" in mode:
            return result
        chunks = []
        notifications = set()
        requests = set()

        def on_event(msg):
            params = msg.get("params", {})
            if "id" in msg:
                requests.add(msg["method"])
            if msg["method"] != "session/update":
                return
            update = params.get("update", {})
            kind = update.get("sessionUpdate")
            if kind is not None:
                notifications.add(kind)
            content = update.get("content", {})
            if params.get("sessionId") == session_id and kind == "agent_message_chunk" and content.get("type") == "text":
                chunks.append(content["text"])

        if model and any(item["modelId"] == model for item in session.get("models", {}).get("availableModels", [])):
            result["session/set_model"] = rpc.request("session/set_model", {"sessionId": session_id, "modelId": model})
        try:
            result["session/prompt"] = rpc.request("session/prompt", {
                "sessionId": session_id, "prompt": [{"type": "text", "text": PROMPT}],
            }, on_event)
        except (RuntimeError, TimeoutError) as exc:
            result["liveError"] = str(exc)
        result["updates"] = sorted(notifications)
        result["reverseRequests"] = sorted(requests)
        result["agentText"] = "".join(chunks)
        answer = result["agentText"].strip()
        answer = re.sub(r"^\`\`\`(?:json)?\s*|\s*\`\`\`$", "", answer)
        result["liveTranslationVerified"] = translation_ok(parse_json(answer))
        return result


def capture(probe, binary, timeout, live, model):
    if not binary:
        return {"error": "Executable not found", "contractVerified": False}
    with TemporaryDirectory(prefix="paper-doc2x-probe-") as directory:
        cwd = Path(directory)
        version = ""
        try:
            version = run([binary, "--version"], cwd, timeout)[1].strip()
            result = probe(binary, cwd, timeout, live, model)
        except (OSError, ValueError, RuntimeError, TimeoutError, subprocess.TimeoutExpired) as exc:
            result = {"error": f"{type(exc).__name__}: {exc}", "contractVerified": False}
        return {"binary": str(binary), "version": version, **result}


def discover_mcp_binary(exec_binary):
    candidates = [exec_binary, *sorted(Path.home().glob(".nvm/versions/node/*/bin/codex"), reverse=True)]
    for candidate in filter(None, candidates):
        _, stdout, _ = run([candidate, "mcp-server", "--help"], ROOT, 10)
        if "Usage: codex mcp-server" in stdout:
            return str(candidate)
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex-mcp", help="Override the auto-discovered MCP-capable Codex executable")
    parser.add_argument("--codex-exec", default=shutil.which("codex"))
    parser.add_argument("--agy", default=shutil.which("agy") or str(Path.home() / ".local/bin/agy"))
    parser.add_argument("--codex-model", help="Pin a model for Codex exec")
    parser.add_argument("--codex-mcp-model", help="Pin a model for the MCP-capable Codex binary")
    parser.add_argument("--agy-model", help="Pin an AGY model discovered with agy models")
    parser.add_argument("--timeout", type=int, default=75, choices=range(10, 91), metavar="10–90")
    parser.add_argument("--no-live", action="store_true", help="Read local capabilities without requesting translations")
    parser.add_argument("--output", type=Path, default=ROOT / "backend/app/providers/PROTOCOL_NOTES.md")
    args = parser.parse_args()
    probes = {
        "Codex MCP": (codex_mcp, args.codex_mcp or discover_mcp_binary(args.codex_exec), args.codex_mcp_model),
        "Codex exec": (codex_exec, args.codex_exec, args.codex_model),
        "AGY print": (agy_print, args.agy, args.agy_model),
        "AGY ACP": (agy_acp, args.agy, args.agy_model),
    }
    with ThreadPoolExecutor(max_workers=len(probes)) as pool:
        futures = {
            name: pool.submit(capture, probe, binary, args.timeout, not args.no_live, model)
            for name, (probe, binary, model) in probes.items()
        }
        results = {name: redact(future.result()) for name, future in futures.items()}

    lines = [
        "# Local agent protocol probe",
        "",
        f"Observed on {date.today().isoformat()} using `python scripts/probe_local_agents.py`.",
        "The synthetic translation contains one formula placeholder. Session identifiers and temporary paths are redacted.",
        "",
        "See [Adapter integration notes](PROTOCOL_GUIDE.md) for command and response handling.",
    ]
    for name, result in results.items():
        lines.extend(["", f"## {name}", "", "```json", json.dumps(result, indent=2, ensure_ascii=False), "```"])
        discovery = "verified" if result.get("contractVerified") else "failed"
        live = result.get("liveTranslationVerified")
        status = "verified" if live else "unverified"
        print(f"{name}: contract {discovery}, live translation {status}")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text("\n".join(lines) + "\n")
    print(args.output)
    return int(not all(result.get("contractVerified") for result in results.values()))


if __name__ == "__main__":
    raise SystemExit(main())
