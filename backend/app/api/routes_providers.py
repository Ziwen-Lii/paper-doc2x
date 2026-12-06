from datetime import UTC, datetime
from typing import Literal
from uuid import uuid4
import json

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from ..providers.base import BatchContext, Provider, TranslateItem

router = APIRouter(prefix="/api/providers", tags=["providers"])
ProviderKind = Literal[
    "openai_compat", "anthropic", "gemini", "codex_app_server", "codex_mcp",
    "codex_exec", "agy_print", "agy_acp", "agy_mcp_bridge", "claude_cli", "generic_mcp",
]
API_KINDS = {"openai_compat", "anthropic", "gemini"}
SECRET_FIELDS = {"api_key", "apikey", "access_token", "token", "password", "secret", "authorization"}


class ProviderProfile(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    kind: ProviderKind
    config: dict = Field(default_factory=dict)
    concurrency_limit: int | None = Field(default=None, ge=1, le=16)
    is_default: bool = False


def visible_config(config: dict, *, redacted: bool = False) -> dict:
    visible = {}
    for key, value in config.items():
        sensitive = redacted or key.lower() in SECRET_FIELDS or key.lower().endswith(("_secret", "_key", "_token"))
        if isinstance(value, dict):
            visible[key] = visible_config(value, redacted=sensitive or key.lower() in {"env", "headers"})
        elif not sensitive:
            visible[key] = value
    return visible


def profile_record(row, *, include_secrets: bool = False) -> dict:
    result = dict(row)
    config = json.loads(result.pop("config_json"))
    result["config"] = config if include_secrets else visible_config(config)
    result["is_default"] = bool(result["is_default"])
    return result


async def require_profile(database, provider_id: str, *, include_secrets: bool = False) -> dict:
    async with database.connect() as connection:
        row = await (await connection.execute(
            "SELECT * FROM provider_profiles WHERE id = ?", (provider_id,)
        )).fetchone()
    if row is None:
        raise HTTPException(404, "Provider not found")
    return profile_record(row, include_secrets=include_secrets)


def build_provider(profile: dict) -> Provider:
    from ..providers.agy_adapter import AgyAcpProvider, AgyPrintProvider
    from ..providers.api_anthropic import AnthropicProvider
    from ..providers.api_gemini import GeminiProvider
    from ..providers.api_openai import OpenAICompatibleProvider
    from ..providers.claude_adapter import ClaudeCliProvider
    from ..providers.codex_adapter import CodexAppServerProvider, CodexExecProvider, CodexMcpProvider
    from ..providers.mcp_client import GenericMcpProvider

    kind = profile["kind"]
    config = {**profile["config"], "concurrency_limit": profile["concurrency_limit"],
              "concurrency": profile["concurrency_limit"]}
    if kind == "agy_mcp_bridge":
        import sys
        from ..config import ROOT

        config = {
            **config,
            "transport": "stdio",
            "command": sys.executable,
            "args": ["-m", "bridges.agy_mcp_bridge"],
            "cwd": str(ROOT),
            "tool": "translate_academic_batch",
            "field_map": {"prompt": "{{prompt}}", "output_schema": "{{json_schema}}"},
        }
        env = {}
        if config.get("binary"):
            env["PAPER_DOC2X_AGY_BINARY"] = config["binary"]
        if config.get("model"):
            env["PAPER_DOC2X_AGY_MODEL"] = config["model"]
        config["env"] = env
    provider = {
        "agy_acp": AgyAcpProvider,
        "agy_print": AgyPrintProvider,
        "agy_mcp_bridge": GenericMcpProvider,
        "anthropic": AnthropicProvider,
        "claude_cli": ClaudeCliProvider,
        "codex_app_server": CodexAppServerProvider,
        "codex_exec": CodexExecProvider,
        "codex_mcp": CodexMcpProvider,
        "gemini": GeminiProvider,
        "generic_mcp": GenericMcpProvider,
        "openai_compat": OpenAICompatibleProvider,
    }[kind](config)
    provider.kind = kind
    provider.concurrency_limit = profile["concurrency_limit"]
    return provider


def concurrency_for(profile: ProviderProfile) -> int:
    if profile.kind in API_KINDS:
        return profile.concurrency_limit or (4 if profile.kind == "openai_compat" else 2)
    return min(profile.concurrency_limit or 1, 2)


def merged_profile_config(old: dict, new: dict) -> dict:
    result = old.copy()
    for key, value in new.items():
        if value is None:
            result.pop(key, None)
        elif isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = merged_profile_config(result[key], value)
        else:
            result[key] = value
    return result


@router.get("")
async def list_providers(request: Request):
    async with request.app.state.database.connect() as connection:
        rows = await connection.execute_fetchall(
            "SELECT * FROM provider_profiles ORDER BY is_default DESC, created_at, id"
        )
    return [profile_record(row) for row in rows]


@router.get("/{provider_id}")
async def get_provider(request: Request, provider_id: str):
    return await require_profile(request.app.state.database, provider_id)


@router.post("", status_code=201)
async def create_provider(request: Request, profile: ProviderProfile):
    database = request.app.state.database
    provider_id = uuid4().hex
    async with database.connect() as connection:
        if profile.is_default:
            await connection.execute("UPDATE provider_profiles SET is_default = 0")
        await connection.execute(
            """INSERT INTO provider_profiles (id, name, kind, config_json, concurrency_limit, is_default, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (provider_id, profile.name, profile.kind, json.dumps(profile.config), concurrency_for(profile),
             profile.is_default, datetime.now(UTC).isoformat()),
        )
        await connection.commit()
    return await require_profile(database, provider_id)


@router.put("/{provider_id}")
async def update_provider(request: Request, provider_id: str, profile: ProviderProfile):
    database = request.app.state.database
    async with database.connect() as connection:
        await connection.execute("BEGIN IMMEDIATE")
        row = await (await connection.execute(
            "SELECT kind, config_json FROM provider_profiles WHERE id = ?", (provider_id,)
        )).fetchone()
        if not row:
            raise HTTPException(404, "Provider not found")
        config = (
            merged_profile_config(json.loads(row["config_json"]), profile.config)
            if row["kind"] == profile.kind else profile.config
        )
        if profile.is_default:
            await connection.execute("UPDATE provider_profiles SET is_default = 0")
        await connection.execute(
            """UPDATE provider_profiles SET name = ?, kind = ?, config_json = ?,
               concurrency_limit = ?, is_default = ? WHERE id = ?""",
            (profile.name, profile.kind, json.dumps(config), concurrency_for(profile),
             profile.is_default, provider_id),
        )
        await connection.commit()
    return await require_profile(database, provider_id)


@router.delete("/{provider_id}", status_code=204)
async def delete_provider(request: Request, provider_id: str):
    database = request.app.state.database
    async with database.connect() as connection:
        active = await (await connection.execute(
            """SELECT 1 FROM translation_jobs WHERE provider_id = ?
               AND status IN ('queued', 'running', 'paused') LIMIT 1""", (provider_id,)
        )).fetchone()
        if active:
            raise HTTPException(409, "This provider has an unfinished translation job.")
        result = await connection.execute("DELETE FROM provider_profiles WHERE id = ?", (provider_id,))
        if result.rowcount == 0:
            raise HTTPException(404, "Provider not found")
        await connection.commit()


@router.post("/{provider_id}/test")
async def test_provider(request: Request, provider_id: str, translate: bool = False):
    profile = await require_profile(request.app.state.database, provider_id, include_secrets=True)
    try:
        provider = build_provider(profile)
    except (ValueError, RuntimeError, TimeoutError) as error:
        return {"ok": False, "latency_ms": 0, "message": str(error), "tools": []}

    try:
        health = (await provider.healthcheck()).model_dump()
        if health["ok"] and translate:
            outputs = await provider.translate_batch(
                [TranslateItem(id="probe", type="paragraph", text="The result follows from [[MATH_0]].")],
                BatchContext(),
            )
            response = next((out.zh for out in outputs if out.id == "probe"), "")
            health["translation"] = response
            health["ok"] = len(outputs) == 1 and response.count("[[MATH_0]]") == 1
            if not health["ok"]:
                health["message"] = "The test translation changed the original formula token."
        return health
    except (ValueError, RuntimeError, TimeoutError) as error:
        return {"ok": False, "latency_ms": 0, "message": str(error), "tools": []}
    finally:
        await provider.aclose()
