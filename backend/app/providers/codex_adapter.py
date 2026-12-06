import asyncio
from contextlib import asynccontextmanager, suppress
from datetime import timedelta
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from .base import ProviderError
from .cli_common import (
    MAX_OUTPUT, TEXT_ONLY, CliProvider, JsonLineSession, RpcError, SessionPool,
    codex_environment, open_process, resolve_binary, response_text, run_cli,
)


DESKTOP_CODEX = Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex")
CODEX_GUARDS = (
    "-c", 'web_search="disabled"',
    "-c", "features.shell_tool=false",
    "-c", 'shell_environment_policy.inherit="none"',
)
CLIENT = {"name": "paper-doc2x", "version": "0.1.0"}


def codex_candidates() -> list[str | Path]:
    return ["codex", DESKTOP_CODEX, *Path.home().glob(".nvm/versions/node/*/bin/codex")]


def app_server_refusal(message: dict) -> dict | None:
    method = message["method"]
    if method in {"item/commandExecution/requestApproval", "item/fileChange/requestApproval"}:
        return {"result": {"decision": "decline"}}
    if method == "item/permissions/requestApproval":
        return {"result": {"permissions": {}, "scope": "turn"}}
    if method == "mcpServer/elicitation/request":
        return {"result": {"action": "decline", "content": None}}
    return None


class CodexExecProvider(CliProvider):
    kind = "codex_exec"

    async def healthcheck(self):
        async def check():
            with TemporaryDirectory(prefix="paper-doc2x-codex-") as path:
                binary = resolve_binary(self.binary, codex_candidates())
                code, output = await run_cli((binary, "exec", "--help"), cwd=Path(path), timeout=10)
                if code or "--output-schema" not in output or "--ephemeral" not in output:
                    raise ProviderError("This Codex installation does not advertise structured, ephemeral exec.")
                return {"ok": True, "message": "Codex exec is available in read-only, ephemeral mode."}

        return await self.measured_health(check)

    async def generate(self, prompt, schema=None, *, section=""):
        async with self.permits:
            with TemporaryDirectory(prefix="paper-doc2x-codex-") as path:
                root = Path(path)
                binary = resolve_binary(self.binary, codex_candidates())
                env = await codex_environment(root)
                _, help_text = await run_cli((binary, "--help"), cwd=root, timeout=min(self.timeout, 8))
                supports_daemon_flag = "--no-daemon" in help_text
                args = [binary]
                if supports_daemon_flag:
                    args.append("--no-daemon")
                args.extend([
                    "-a", "never", "exec", "--sandbox", "read-only", "--ephemeral",
                    "--skip-git-repo-check", "--ignore-user-config", "--ignore-rules", *CODEX_GUARDS,
                    "-c", 'model_reasoning_effort="low"',
                ])
                if supports_daemon_flag and os.uname().sysname == "Darwin":
                    args.extend(["-c", "features.respect_system_proxy=true"])
                if self.model:
                    args.extend(["--model", self.model])
                if schema is not None:
                    schema_path = root / "output.schema.json"
                    schema_path.write_text(json.dumps(schema))
                    args.extend(["--output-schema", str(schema_path)])
                answer_path = root / "answer.txt"
                args.extend(["--json", "-o", str(answer_path), "-"])
                status, _ = await run_cli(args, cwd=root, timeout=self.timeout, text=TEXT_ONLY + prompt, env=env)
                if status:
                    raise ProviderError(f"Codex exec exited with status {status}. Check login and model availability.")
                if not answer_path.is_file() or answer_path.stat().st_size > MAX_OUTPUT:
                    raise ProviderError("Codex exec did not return a bounded final answer.")
                return response_text(answer_path.read_text())


class CodexAppServerProvider(CliProvider):
    kind = "codex_app_server"

    def __init__(self, config):
        super().__init__(config)
        self.pool = SessionPool(self.concurrency_limit)
        self.model = self.model or "gpt-6.2-sol"

    @asynccontextmanager
    async def _connect(self):
        with TemporaryDirectory(prefix="paper-doc2x-codex-app-") as path:
            root = Path(path)
            workspace = root / "workspace"
            workspace.mkdir()
            candidates = [DESKTOP_CODEX, *codex_candidates()]
            binary = resolve_binary(self.binary, candidates)
            env = await codex_environment(workspace, isolated_home=root / "codex-home")
            args = [binary, "app-server", "--listen", "stdio://", *CODEX_GUARDS]
            if os.uname().sysname == "Darwin":
                args.extend(["-c", "features.respect_system_proxy=true"])
            async with open_process(args, cwd=workspace, env=env) as process:
                rpc = JsonLineSession(process, versioned=False, deny=app_server_refusal)
                await rpc.request("initialize", {"clientInfo": CLIENT, "capabilities": {"experimentalApi": True}})
                await rpc.send({"method": "initialized"})
                yield rpc, workspace

    async def healthcheck(self):
        async def check():
            async with self.deadline(), self._connect() as (rpc, _):
                result = await rpc.request("account/read", {"refreshToken": False})
                if result.get("requiresOpenaiAuth") and not result.get("account"):
                    raise ProviderError("Codex App Server requires an existing Codex login.")
                return {"ok": True, "message": "Codex App Server initialized with the current login."}

        return await self.measured_health(check)

    async def _thread(self, rpc, workspace, slot, section):
        if slot.session_id:
            try:
                await rpc.request("thread/unsubscribe", {"threadId": slot.session_id})
            except RpcError as error:
                if error.code != -32601:
                    raise
        result = await rpc.request("thread/start", {
            "cwd": str(workspace),
            "model": self.model,
            "sandbox": "read-only",
            "approvalPolicy": "never",
            "ephemeral": True,
            "developerInstructions": TEXT_ONLY.strip(),
        })
        thread = result.get("thread", {})
        sandbox = result.get("sandbox", {})
        if (thread.get("ephemeral") is not True or result.get("approvalPolicy") != "never"
                or sandbox.get("type") != "readOnly" or sandbox.get("networkAccess") is not False
                or not isinstance(thread.get("id"), str)):
            raise ProviderError("Codex App Server did not confirm the ephemeral read-only policy.")
        slot.session_id, slot.section, slot.batches = thread["id"], section, 0

    async def generate(self, prompt, schema=None, *, section=""):
        async with self.pool.lease() as slot, self.deadline():
            rpc, workspace = slot.resource or await slot.connect(self._connect())
            if slot.needs_rotation(section):
                await self._thread(rpc, workspace, slot, section)
            params = {
                "threadId": slot.session_id,
                "input": [{"type": "text", "text": TEXT_ONLY + prompt}],
                "effort": "low",
                "approvalPolicy": "never",
                "sandboxPolicy": {"type": "readOnly", "networkAccess": False},
            }
            if schema is not None:
                params["outputSchema"] = schema
            result = await rpc.request("turn/start", params, keep_events=True)
            turn = result.get("turn", {})
            turn_id = turn.get("id")
            if not isinstance(turn_id, str):
                raise ProviderError("Codex App Server did not start a turn.")
            answer = None
            while True:
                event = await rpc.event()
                data = event.get("params", {})
                if data.get("threadId") != slot.session_id:
                    continue
                if event.get("method") == "item/completed" and data.get("turnId") == turn_id:
                    item = data.get("item", {})
                    if item.get("type") == "agentMessage" and item.get("phase") in {None, "final_answer"}:
                        answer = item.get("text")
                if event.get("method") == "turn/completed" and data.get("turn", {}).get("id") == turn_id:
                    if data["turn"].get("status") != "completed":
                        raise ProviderError("Codex App Server did not complete the turn. Check login, proxy, and model availability.")
                    slot.batches += 1
                    return response_text(answer)

    async def aclose(self):
        await self.pool.aclose()


class _SdkCodexSession:
    """Keep the SDK's AnyIO scopes in the task that opens them."""

    def __init__(self, params, timeout):
        self.params = params
        self.timeout = timeout
        self.ready = asyncio.get_running_loop().create_future()
        self.requests = asyncio.Queue()
        self.task = asyncio.create_task(self._serve())

    async def _serve(self):
        try:
            with open(os.devnull, "w") as stderr:
                async with stdio_client(self.params, errlog=stderr) as streams:
                    async with ClientSession(*streams, read_timeout_seconds=timedelta(seconds=self.timeout)) as session:
                        await session.initialize()
                        self.ready.set_result(None)
                        while True:
                            name, args, future = await self.requests.get()
                            try:
                                result = await getattr(session, name)(*args)
                            except Exception:
                                if not future.done():
                                    future.set_exception(ProviderError(f"Legacy Codex MCP {name} failed or timed out."))
                            else:
                                if not future.done():
                                    future.set_result(result)
        except Exception:
            if not self.ready.done():
                self.ready.set_exception(ProviderError("Legacy Codex MCP failed to initialize."))

    async def call(self, name, *args):
        if self.task.done():
            raise ProviderError("The legacy Codex MCP process has stopped.")
        future = asyncio.get_running_loop().create_future()
        await self.requests.put((name, args, future))
        return await future

    async def aclose(self):
        self.task.cancel()
        with suppress(asyncio.CancelledError):
            await self.task


class CodexMcpProvider(CliProvider):
    kind = "codex_mcp"

    def __init__(self, config):
        super().__init__(config)
        self.pool = SessionPool(self.concurrency_limit)

    async def _binary(self, cwd):
        candidates = [self.binary] if self.binary else codex_candidates()
        for candidate in candidates:
            binary = shutil.which(str(Path(candidate).expanduser()))
            if binary:
                status, output = await run_cli((binary, "mcp-server", "--help"), cwd=cwd, timeout=6)
                if status == 0 and "Usage: codex mcp-server" in output:
                    return binary
        raise ProviderError("No installed Codex binary offers the legacy mcp-server command. Select App Server or Codex exec.")

    @asynccontextmanager
    async def _connect(self):
        with TemporaryDirectory(prefix="paper-doc2x-codex-mcp-") as path:
            root = Path(path)
            workspace = root / "workspace"
            workspace.mkdir()
            binary = await self._binary(workspace)
            env = await codex_environment(workspace, isolated_home=root / "codex-home")
            params = StdioServerParameters(
                command=binary, args=["mcp-server", *CODEX_GUARDS, "-c", 'sandbox_mode="read-only"'],
                cwd=str(workspace), env=env,
            )
            connection = _SdkCodexSession(params, self.timeout)
            try:
                await connection.ready
                tools = await connection.call("list_tools")
                by_name = {tool.name: tool for tool in tools.tools}
                if not {"codex", "codex-reply"} <= by_name.keys():
                    raise ProviderError("Legacy Codex MCP did not advertise codex and codex-reply.")
                yield connection, workspace, by_name
            finally:
                await connection.aclose()

    async def healthcheck(self):
        async def check():
            async with self.deadline(), self._connect() as (_, _, tools):
                return {
                    "ok": True, "message": "Legacy Codex MCP tool discovery succeeded. Test translation to check model availability.",
                    "tools": [tool.model_dump(by_alias=True, exclude_none=True) for tool in tools.values()],
                }

        return await self.measured_health(check)

    async def generate(self, prompt, schema=None, *, section=""):
        async with self.pool.lease() as slot, self.deadline():
            connection, workspace, _ = slot.resource or await slot.connect(self._connect())
            guarded = TEXT_ONLY + prompt
            if schema is not None:
                guarded += "\nReturn one JSON object conforming to this schema.\n" + json.dumps(schema)
            if slot.needs_rotation(section):
                arguments = {
                    "prompt": guarded, "cwd": str(workspace), "sandbox": "read-only",
                    "approval-policy": "never", "developer-instructions": TEXT_ONLY.strip(),
                    "config": {"ephemeral": True, "model_reasoning_effort": "low"},
                }
                if self.model:
                    arguments["model"] = self.model
                result = await connection.call("call_tool", "codex", arguments)
                slot.section, slot.batches = section, 0
            else:
                result = await connection.call("call_tool", "codex-reply", {"threadId": slot.session_id, "prompt": guarded})
            if result.isError:
                raise ProviderError("Legacy Codex MCP returned a tool error. Check login and model compatibility.")
            output = result.structuredContent or {}
            if not isinstance(output.get("threadId"), str):
                raise ProviderError("Legacy Codex MCP output is missing the thread ID.")
            slot.session_id = output["threadId"]
            slot.batches += 1
            return response_text(output.get("content"))

    async def aclose(self):
        await self.pool.aclose()
