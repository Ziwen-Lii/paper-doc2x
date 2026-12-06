# Local provider integration

The [protocol capture](PROTOCOL_NOTES.md) records the installed binaries and their observed responses. The Phase 0 discovery check is `python scripts/probe_local_agents.py --no-live`. Running the script without this switch also sends one synthetic translation per provider. A discovery success and a live translation success are logged separately.

## Codex MCP

- The desktop-bundled executable on `PATH` reports `0.171.0-alpha.13.2`. The installed NVM executable reports `0.130.0` and exposes the MCP server. Select the binary by inspecting `mcp-server --help`. Pass an explicit executable when needed.
- The legacy executable rejects the host Codex configuration because that configuration uses the newer `ultra` reasoning enum. A per-process `-c model_reasoning_effort=...` override still hits the config parse error. A temporary `CODEX_HOME` allows the MCP server to start with its own configuration. The live probe can reference an existing file-backed login through a temporary symlink outside the project directory.
- The server speaks newline-delimited JSON-RPC. Call `initialize`, send `notifications/initialized`, then call `tools/list`. Start a session with `codex`, supplying `prompt`, `approval-policy: never` and `sandbox: read-only`. Continue with `codex-reply` using `threadId` and `prompt`.
- The tool advertises `structuredContent.content` as the assistant's text and `structuredContent.threadId` as the session identifier. Check `isError` before extracting text. The value of `content` from a successful translation must itself parse and pass the placeholder/ID check.
- The legacy MCP process reached `session_configured`, `mcp_startup_complete`, `task_started` and `user_message` with its existing ChatGPT login, the bundled `gpt-5.4-mini` model and macOS system proxy forwarding. The live call timed out before returning output. An earlier legacy exec attempt emitted a model-catalog parse warning about the newer `max` enum. That warning establishes catalog drift. The MCP timeout's immediate cause remains unconfirmed.

## Codex App Server

OpenAI removed the Codex-hosted MCP command and identifies App Server as the migration route for integrations that need streamed events and thread history. App Server has its own JSON-RPC methods and is labeled experimental. The installed desktop binary `0.171.0-alpha.13.2` passed a live isolated translation with `gpt-6.2-sol`, including the structured response schema and `[[MATH_0]]` placeholder. [Codex MCP removal and migration](https://developers.openai.com/codex/mcp-server), [Codex App Server protocol](https://developers.openai.com/codex/app-server/).

Reproduce the live test with `.venv/bin/python scripts/probe_codex_app_server.py`. Add `--no-live` to generate and check the installed JSON Schema and initialize the server without sending a translation. The probe launches `codex app-server --listen stdio://` with shell and web tools disabled, scoped macOS proxy forwarding, and a temporary Codex home referencing the existing login.

1. Send `initialize` with `clientInfo` and `capabilities: {"experimentalApi": true}`, then send the `initialized` notification. Stdio uses one JSON message per line without a `jsonrpc` field in the verified exchange.
2. Call `thread/start` with an isolated absolute `cwd`, `model: "gpt-6.2-sol"`, `sandbox: "read-only"`, `approvalPolicy: "never"`, and `ephemeral: true`. The reply confirmed `thread.ephemeral: true`, `thread.path: null`, and `sandbox: {"type":"readOnly","networkAccess":false}`.
3. Call `turn/start` with the returned `threadId`, `input: [{"type":"text","text":"…"}]`, the translation JSON Schema as `outputSchema`, `effort: "low"`, `approvalPolicy: "never"`, and `sandboxPolicy: {"type":"readOnly","networkAccess":false}`. The immediate result has `turn.status: "inProgress"`. Reject server-initiated requests. The probe received none.
4. Match the thread and turn IDs on `item/completed` and use the completed `agentMessage` with `phase: "final_answer"`. Parse `params.item.text` as JSON. Then require `turn/completed` with `params.turn.status: "completed"` for the same turn.

The live result contained these fields.

```json
{
  "method": "item/completed",
  "params": {
    "threadId": "<redacted>",
    "turnId": "<redacted>",
    "item": {
      "type": "agentMessage",
      "phase": "final_answer",
      "text": "{\"translations\":[{\"id\":\"probe\",\"zh\":\"该实验测量 [[MATH_0]]。\"}]}"
    }
  }
}
```

The installed schema defines the read-only policy with only `type` and `networkAccess`. Check the local generator via `codex app-server generate-json-schema --out DIR --experimental` before depending on newer fields. Codex exec remains a separately verified one-shot route.

## Codex exec

Run `codex --no-daemon -a never exec --sandbox read-only --ephemeral --skip-git-repo-check --ignore-user-config --ignore-rules --output-schema SCHEMA --json -o LAST_MESSAGE -` from an isolated working directory with the bundled executable. Send the prompt to stdin. The JSONL stream emits `thread.started`, `turn.started`, `item.completed` and `turn.completed`. Read the final-message file after a successful exit and validate its JSON.

The bundled binary completed a live schema-constrained translation on this Mac with `gpt-6.2-sol`, `-c features.respect_system_proxy=true`, and per-process `HTTP_PROXY` and `HTTPS_PROXY` values read from the enabled macOS proxy settings. The launch keeps the sandbox read-only and disables the model's shell and web tools. The original shell environment had no proxy variables, and `--ignore-user-config` omitted the user's proxy preference.

## AGY print

- The installed executable is `1.5.25`. The documented equivalent flags are `-p`, `--print` and `--prompt`. Use `-p PROMPT` as the last two argv elements. A bare `-p` followed by other flags failed because it consumed the next flag as the prompt. On this version, passing an empty argv prompt and piping ordinary text on stdin returned an empty-prompt error.
- The installed CLI reported the following JSON envelope keys for the empty-prompt error. The `response` field is a string, the `status` is `ERROR`, and the diagnostic also appears on stderr.

```json
{
  "conversation_id": "",
  "status": "ERROR",
  "response": "",
  "error": "Error: empty prompt. Usage: agy --print \"your prompt here\"",
  "duration_seconds": 0.000144958,
  "num_turns": 0,
  "usage": {
    "input_tokens": 0,
    "output_tokens": 0,
    "thinking_tokens": 0,
    "cache_read_tokens": 0,
    "total_tokens": 0
  },
  "finished_reason": "error"
}
```

- With `--json-schema SCHEMA`, consume `structured_output` first. In the live print run the string `response` contains two JSON objects concatenated with newlines, whereas `structured_output` contains one validated translation.
- Use `--input-format stream-json --output-format stream-json` without `-p` to send paper text through stdin. Write a single `{"event":"user","message":{"content":"…"}}` line then close stdin. The installed CLI emitted `init`, `step_update` and a final `result`. Read `result.structured_output` and check `result.status == "SUCCESS"`. The live run completed in 7.7 seconds and retained the formula placeholder.
- Both AGY print transports use `--disable-slash-commands --mode plan --sandbox`. Pin strict permissions and deny model-initiated shell, filesystem, web and MCP operations through session-only `--settings`. The supplied plan's `auto` mode lets the CLI approve workspace file edits and outside-workspace reads. [Antigravity headless mode](https://antigravity.google/docs/cli/headless/), [Antigravity permissions](https://antigravity.google/docs/permissions/).

## AGY ACP

- Start `agy acp --sandbox --disable-telemetry --include-default-customizations=false`. Negotiate ACP v1 via `initialize`. Request `session/new` with an isolated absolute `cwd` and `mcpServers: []`. The real reply advertises `models`, `modes` and `configOptions` alongside `sessionId`.
- The probe advertises no client filesystem or terminal access. Select the advertised `plan` mode with `session/set_mode` before sending a synthetic `session/prompt`. Pass the session ID and `prompt: [{"type":"text","text":"…"}]`.
- Response text arrives via `session/update`. Collect `params.update.content.text` only when the update is `agent_message_chunk` for the active session. The original `session/prompt` request eventually resolves with a result such as `{"stopReason":"end_turn"}`. Keep server requests separate from notifications and results. Reject every `session/request_permission` through its `reject_once` option when offered. Reject all other client-side tool methods.
- ACP permission callbacks limit actions delegated to the client. The CLI sandbox and mode govern its own tools. [ACP initialization](https://agentclientprotocol.com/protocol/v1/initialization), [ACP session setup](https://agentclientprotocol.com/protocol/v1/session-setup), [ACP prompt turn](https://agentclientprotocol.com/protocol/v1/prompt-turn), [ACP tool permission requests](https://agentclientprotocol.com/protocol/v1/tool-calls).
