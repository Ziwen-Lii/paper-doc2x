from contextlib import asynccontextmanager
import json
from math import ceil
from pathlib import Path
from tempfile import TemporaryDirectory

from .base import FatalProviderError, ProviderError
from .cli_common import (
    MAX_OUTPUT, TEXT_ONLY, CliProvider, JsonLineSession, RpcError, SessionPool,
    decode_line, open_process, proxy_environment, resolve_binary, response_text,
    run_cli_with_stderr,
)


AGY_SETTINGS = json.dumps({
    "toolPermission": "strict",
    "allowNonWorkspaceAccess": False,
    "permissions": {
        "allow": [],
        "deny": [
            "command(*)", "unsandboxed(*)", "read_file(*)", "write_file(*)",
            "read_url(*)", "execute_url(*)", "mcp(*)",
        ],
    },
})


def acp_refusal(message: dict) -> dict | None:
    if message.get("method") != "session/request_permission":
        return None
    choices = message.get("params", {}).get("options", [])
    reject = next((option for option in choices if option.get("kind") == "reject_once"), None)
    outcome = {"outcome": "cancelled"} if reject is None else {
        "outcome": "selected", "optionId": reject["optionId"],
    }
    return {"result": {"outcome": outcome}}


class _AgyProvider(CliProvider):
    def executable(self):
        return resolve_binary(self.binary, ["agy", Path.home() / ".local/bin/agy"])


class AgyPrintProvider(_AgyProvider):
    kind = "agy_print"

    async def healthcheck(self):
        async def check():
            with TemporaryDirectory(prefix="paper-doc2x-agy-") as path:
                root = Path(path)
                env = await proxy_environment(root)
                code, stdout, stderr = await run_cli_with_stderr(
                    (self.executable(), "models"), cwd=root, timeout=self.timeout, env=env,
                )
                if code:
                    suffix = f" ({stderr})" if stderr else ""
                    raise FatalProviderError(f"AGY could not list models. Check that AGY is signed in.{suffix}")
                models = {line.split("\t")[0] for line in stdout.splitlines() if "\t" in line}
                if self.model and models and self.model not in models:
                    raise FatalProviderError("The selected AGY model is outside the installed CLI's model list.")
                return {"ok": True, "message": "AGY print mode can list the available models."}

        return await self.measured_health(check)

    async def generate(self, prompt, schema=None, *, section=""):
        async with self.permits:
            with TemporaryDirectory(prefix="paper-doc2x-agy-") as path:
                root = Path(path)
                env = await proxy_environment(root)
                args = [
                    self.executable(), "--input-format", "stream-json", "--output-format", "stream-json",
                    "--mode", "plan", "--sandbox", "--disable-slash-commands", "--settings", AGY_SETTINGS,
                    "--log-file", str(root / "agent.log"), "--print-timeout", f"{ceil(self.timeout)}s",
                ]
                if self.model:
                    args.extend(["--model", self.model])
                if schema is not None:
                    schema_path = root / "output.schema.json"
                    schema_path.write_text(json.dumps(schema))
                    args.extend(["--json-schema", str(schema_path)])
                envelope = {"event": "user", "message": {"content": TEXT_ONLY + prompt}}
                status, stdout, stderr = await run_cli_with_stderr(
                    args, cwd=root, timeout=self.timeout,
                    text=json.dumps(envelope, ensure_ascii=False) + "\n", env=env,
                )
                if status:
                    suffix = f" ({stderr})" if stderr else ""
                    raise ProviderError(f"AGY print exited with status {status}. Check login and selected model.{suffix}")
                result = None
                for line in stdout.splitlines():
                    if line.strip():
                        try:
                            event = decode_line(line)
                        except ProviderError:
                            continue
                        if event.get("event") == "result":
                            result = event.get("result")
                if not isinstance(result, dict) or result.get("status") != "SUCCESS":
                    err_detail = str(result.get("error") or "")[:240] if isinstance(result, dict) else stderr
                    suffix = f": {err_detail}" if err_detail else ""
                    raise ProviderError(f"AGY print did not return a successful result event{suffix}")
                output = result.get("structured_output")
                return response_text(output if isinstance(output, dict) else result.get("response"))


class AgyAcpProvider(_AgyProvider):
    kind = "agy_acp"

    def __init__(self, config):
        super().__init__(config)
        self.pool = SessionPool(self.concurrency_limit)

    @asynccontextmanager
    async def _connect(self):
        with TemporaryDirectory(prefix="paper-doc2x-agy-acp-") as path:
            root = Path(path)
            workspace = root / "workspace"
            workspace.mkdir()
            env = await proxy_environment(workspace)
            command = [
                self.executable(), "--settings", AGY_SETTINGS, "acp",
                "--sandbox", "--disable-telemetry", "--include-default-customizations=false",
                "--log-file", str(root / "agent.log"),
            ]
            async with open_process(command, cwd=workspace, env=env) as process:
                rpc = JsonLineSession(process, versioned=True, deny=acp_refusal)
                init = await rpc.request("initialize", {
                    "protocolVersion": 1,
                    "clientCapabilities": {
                        "fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False,
                    },
                    "clientInfo": {"name": "paper-doc2x", "version": "0.1.0"},
                })
                if init.get("protocolVersion") != 1:
                    raise ProviderError("AGY ACP did not negotiate protocol version 1.")
                yield rpc, workspace

    async def _session(self, rpc, workspace, slot, section):
        if slot.session_id:
            try:
                await rpc.request("session/close", {"sessionId": slot.session_id})
            except RpcError as error:
                if error.code != -32601:
                    raise
        session = await rpc.request("session/new", {"cwd": str(workspace), "mcpServers": []})
        session_id = session.get("sessionId")
        modes_info = session.get("modes") or {}
        modes = {mode["id"] for mode in (modes_info.get("availableModes") or []) if isinstance(mode, dict) and "id" in mode}
        if not isinstance(session_id, str) or "plan" not in modes:
            raise ProviderError("AGY ACP did not return a session with plan mode.")
        await rpc.request("session/set_mode", {"sessionId": session_id, "modeId": "plan"})
        models = session.get("models") or {}
        if self.model:
            available = {
                option["modelId"] for option in (models.get("availableModels") or [])
                if isinstance(option, dict) and "modelId" in option
            }
            if available and self.model not in available:
                raise FatalProviderError("The selected model is unavailable in this AGY ACP session.")
            await rpc.request("session/set_model", {"sessionId": session_id, "modelId": self.model})
        slot.session_id, slot.section, slot.batches = session_id, section, 0
        return self.model or models.get("currentModelId")

    async def healthcheck(self):
        async def check():
            async with self.pool.lease() as slot, self.deadline():
                rpc, workspace = slot.resource or await slot.connect(self._connect())
                model = await self._session(rpc, workspace, slot, "")
                return {"ok": True, "message": "AGY ACP v1 initialized with a plan-mode session.", "model": model}

        return await self.measured_health(check)

    async def generate(self, prompt, schema=None, *, section=""):
        effective_section = section.split(" / ", 1)[0] if section else ""
        async with self.pool.lease() as slot, self.deadline():
            rpc, workspace = slot.resource or await slot.connect(self._connect())
            if slot.needs_rotation(effective_section):
                await self._session(rpc, workspace, slot, effective_section)
            text = TEXT_ONLY + prompt
            if schema is not None:
                text += "\nReturn exactly one JSON object with this schema.\n" + json.dumps(schema)
            chunks = []
            size = 0

            def collect(event):
                nonlocal size
                params = event.get("params", {})
                if event.get("method") != "session/update" or params.get("sessionId") != slot.session_id:
                    return
                update = params.get("update", {})
                kind = update.get("sessionUpdate")
                if kind == "current_mode_update" and update.get("currentModeId") != "plan":
                    raise ProviderError("AGY ACP left the required plan mode.")
                content = update.get("content", {})
                if kind == "agent_message_chunk" and content.get("type") == "text":
                    piece = content.get("text")
                    if isinstance(piece, str):
                        size += len(piece.encode())
                        if size > MAX_OUTPUT:
                            raise ProviderError("AGY ACP exceeded the 4 MiB output limit.")
                        chunks.append(piece)

            result = await rpc.request(
                "session/prompt", {"sessionId": slot.session_id, "prompt": [{"type": "text", "text": text}]},
                notification=collect,
            )
            stop_reason = result.get("stopReason")
            if stop_reason != "end_turn":
                raise ProviderError(f"AGY ACP stopped before completing the request (stopReason={stop_reason}).")
            slot.batches += 1
            return response_text("".join(chunks))

    async def aclose(self):
        await self.pool.aclose()
