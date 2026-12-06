import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .base import ProviderError
from .cli_common import TEXT_ONLY, CliProvider, decode_line, resolve_binary, response_text, run_cli


class ClaudeCliProvider(CliProvider):
    kind = "claude_cli"

    def _binary(self):
        return resolve_binary(self.binary, ("claude", "/opt/homebrew/bin/claude", Path.home() / ".local/bin/claude"))

    async def healthcheck(self):
        async def check():
            with TemporaryDirectory(prefix="paper-doc2x-claude-") as path:
                status, output = await run_cli((self._binary(), "--help"), cwd=Path(path), timeout=8)
                required = ("--safe-mode", "--no-session-persistence", "--json-schema", "--permission-prompts")
                if status or any(flag not in output for flag in required):
                    raise ProviderError("The installed Claude CLI lacks the required isolated print flags.")
                return {"ok": True, "message": "Claude CLI supports restricted, non-persistent print mode."}

        return await self.measured_health(check)

    async def generate(self, prompt, schema=None, *, section=""):
        async with self.permits:
            with TemporaryDirectory(prefix="paper-doc2x-claude-") as path:
                args = [
                    self._binary(), "-p", "--safe-mode", "--restricted", "--no-chrome",
                    "--no-session-persistence", "--disable-slash-commands",
                    "--permission-mode", "dontAsk", "--permission-prompts", "none",
                    "--strict-mcp-config", "--tools", "", "--output-format", "json",
                ]
                if self.model:
                    args.extend(["--model", self.model])
                if schema is not None:
                    args.extend(["--json-schema", json.dumps(schema)])
                status, output = await run_cli(args, cwd=Path(path), timeout=self.timeout, text=TEXT_ONLY + prompt)
                if status:
                    raise ProviderError(f"Claude CLI exited with status {status}. Check login and selected model.")
                payload = decode_line(output)
                if payload.get("is_error") or payload.get("subtype") not in {None, "success"}:
                    raise ProviderError("Claude CLI did not return a successful result.")
                structured = payload.get("structured_output")
                return response_text(structured if isinstance(structured, dict) else payload.get("result"))
