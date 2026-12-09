import asyncio
from contextlib import suppress
from datetime import UTC, datetime
from typing import Literal
from uuid import uuid4
import json

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from ..providers.base import BatchContext, Provider, TranslateItem
from ..providers.model_discovery import discover_models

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


class DiscoverModelsRequest(BaseModel):
    kind: ProviderKind
    config: dict = Field(default_factory=dict)
    provider_id: str | None = None
    refresh: bool = False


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


def with_model_override(profile: dict, model: str | None) -> dict:
    if not model or not model.strip() or model.strip() == profile["config"].get("model"):
        return profile
    config = {**profile["config"], "model": model.strip()}
    if profile["kind"] == "codex_app_server":
        # A temporary model choice should use that model's default service tier.
        config.pop("service_tier", None)
    return {**profile, "config": config}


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

        bridge_args = ["-m", "bridges.agy_mcp_bridge"]
        if config.get("mode"):
            bridge_args.extend(["--mode", str(config["mode"])])
        if config.get("timeout"):
            bridge_args.extend(["--timeout", str(config["timeout"])])
        env = dict(config.get("env") or {}) if isinstance(config.get("env"), dict) else {}
        if config.get("binary"):
            env["PAPER_DOC2X_AGY_BINARY"] = str(config["binary"])
        if config.get("model"):
            env["PAPER_DOC2X_AGY_MODEL"] = str(config["model"])
        config = {
            **config,
            "transport": "stdio",
            "command": sys.executable,
            "args": bridge_args,
            "cwd": str(ROOT),
            "tool": "translate_academic_batch",
            "field_map": {"prompt": "{{prompt}}", "output_schema": "{{json_schema}}"},
            "env": env,
        }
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
        return min(profile.concurrency_limit or (4 if profile.kind == "openai_compat" else 2), 16)
    if profile.kind == "codex_app_server":
        return min(profile.concurrency_limit or 4, 6)
    if profile.kind == "codex_exec":
        return min(profile.concurrency_limit or 2, 4)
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


@router.post("/discover-models")
async def discover_provider_models(request: Request, body: DiscoverModelsRequest):
    config = dict(body.config or {})
    if body.provider_id:
        saved = await require_profile(request.app.state.database, body.provider_id, include_secrets=True)
        if saved["kind"] == body.kind:
            config = merged_profile_config(saved["config"], config)
    return await discover_models(body.kind, config, refresh=body.refresh)


@router.get("/{provider_id}/models")
async def list_provider_models(request: Request, provider_id: str, refresh: bool = False):
    profile = await require_profile(request.app.state.database, provider_id, include_secrets=True)
    return await discover_models(profile["kind"], profile["config"], refresh=refresh)


@router.get("/{provider_id}")
async def get_provider(request: Request, provider_id: str):
    return await require_profile(request.app.state.database, provider_id)


@router.post("", status_code=201)
async def create_provider(request: Request, profile: ProviderProfile):
    database = request.app.state.database
    provider_id = uuid4().hex

    async def _create(connection):
        if profile.is_default:
            await connection.execute("UPDATE provider_profiles SET is_default = 0")
        await connection.execute(
            """INSERT INTO provider_profiles (id, name, kind, config_json, concurrency_limit, is_default, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (provider_id, profile.name, profile.kind, json.dumps(profile.config), concurrency_for(profile),
             profile.is_default, datetime.now(UTC).isoformat()),
        )

    await database.run_write(_create)
    return await require_profile(database, provider_id)


@router.put("/{provider_id}")
async def update_provider(request: Request, provider_id: str, profile: ProviderProfile):
    database = request.app.state.database

    async def _update(connection):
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

    await database.run_write(_update)
    return await require_profile(database, provider_id)


@router.delete("/{provider_id}", status_code=204)
async def delete_provider(request: Request, provider_id: str):
    database = request.app.state.database

    async def _delete(connection):
        active = await (await connection.execute(
            """SELECT 1 FROM translation_jobs WHERE provider_id = ?
               AND status IN ('queued', 'running', 'paused') LIMIT 1""", (provider_id,)
        )).fetchone()
        if active:
            raise HTTPException(409, "This provider has an unfinished translation job.")
        result = await connection.execute("DELETE FROM provider_profiles WHERE id = ?", (provider_id,))
        if result.rowcount == 0:
            raise HTTPException(404, "Provider not found")

    await database.run_write(_delete)


@router.post("/{provider_id}/test")
async def test_provider(request: Request, provider_id: str, translate: bool = False):
    profile = await require_profile(request.app.state.database, provider_id, include_secrets=True)
    try:
        provider = build_provider(profile)
    except Exception as error:
        return {"ok": False, "latency_ms": 0, "message": str(error), "tools": []}

    try:
        async with asyncio.timeout(90):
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
    except TimeoutError:
        return {"ok": False, "latency_ms": 0, "message": "Provider health check timed out after 90s.", "tools": []}
    except Exception as error:
        return {"ok": False, "latency_ms": 0, "message": str(error), "tools": []}
    finally:
        with suppress(Exception):
            await provider.aclose()
