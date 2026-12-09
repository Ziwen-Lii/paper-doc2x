"""Live model discovery and curated model suggestions for all supported providers."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from hashlib import sha256
import time
from urllib.parse import urlsplit

import httpx

from .codex_adapter import CodexAppServerProvider

API_HEADERS = {"Accept": "application/json", "User-Agent": "PaperDoc2X/0.1"}


def is_loopback_url(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return host in {"127.0.0.1", "localhost", "::1"}


def join_url(base: str, path: str) -> str:
    return base.rstrip("/") + "/" + path.lstrip("/")

CURATED_MODELS: dict[str, list[dict]] = {
    "codex_app_server": [
        {"id": "gpt-6-luna", "label": "gpt-6-luna（推荐 · 极速视觉解析与翻译）", "vision": True},
        {"id": "gpt-6.2-sol", "label": "gpt-6.2-sol（高精度学术精译）", "vision": True},
        {"id": "gpt-6.1-terra", "label": "gpt-6.1-terra（均衡多模态）", "vision": True},
        {"id": "gpt-6.2-astra", "label": "gpt-6.2-astra（旗舰推理）", "vision": True},
        {"id": "gpt-5.4", "label": "gpt-5.4", "vision": True},
    ],
    "codex_exec": [
        {"id": "gpt-6-luna", "label": "gpt-6-luna（极速）", "vision": True},
        {"id": "gpt-6.2-sol", "label": "gpt-6.2-sol", "vision": True},
        {"id": "gpt-6.1-terra", "label": "gpt-6.1-terra", "vision": True},
        {"id": "gpt-5.4", "label": "gpt-5.4", "vision": True},
    ],
    "codex_mcp": [
        {"id": "gpt-6-luna", "label": "gpt-6-luna", "vision": False},
        {"id": "gpt-6.2-sol", "label": "gpt-6.2-sol", "vision": False},
    ],
    "agy_print": [
        {"id": "gemini-4-hydrogen-low", "label": "gemini-4-hydrogen-low（快速省额）", "vision": False},
        {"id": "gemini-4-hydrogen", "label": "gemini-4-hydrogen", "vision": False},
        {"id": "gemini-3-pro", "label": "gemini-3-pro", "vision": False},
        {"id": "claude-sonnet-4-5", "label": "claude-sonnet-4-5", "vision": False},
    ],
    "agy_acp": [
        {"id": "gemini-4-hydrogen-low", "label": "gemini-4-hydrogen-low（快速省额）", "vision": False},
        {"id": "gemini-4-hydrogen", "label": "gemini-4-hydrogen", "vision": False},
        {"id": "gemini-3-pro", "label": "gemini-3-pro", "vision": False},
    ],
    "agy_mcp_bridge": [
        {"id": "gemini-4-hydrogen-low", "label": "gemini-4-hydrogen-low", "vision": False},
        {"id": "gemini-4-hydrogen", "label": "gemini-4-hydrogen", "vision": False},
    ],
    "claude_cli": [
        {"id": "sonnet", "label": "sonnet（默认推荐）", "vision": False},
        {"id": "haiku", "label": "haiku（极速）", "vision": False},
        {"id": "opus", "label": "opus（高质量）", "vision": False},
    ],
    "openai_compat": [
        {"id": "gpt-4.1-mini", "label": "gpt-4.1-mini", "vision": True},
        {"id": "gpt-4.1", "label": "gpt-4.1", "vision": True},
        {"id": "gpt-4o", "label": "gpt-4o", "vision": True},
        {"id": "gpt-4o-mini", "label": "gpt-4o-mini", "vision": True},
        {"id": "deepseek-chat", "label": "deepseek-chat", "vision": False},
        {"id": "deepseek-reasoner", "label": "deepseek-reasoner", "vision": False},
    ],
    "anthropic": [
        {"id": "claude-sonnet-4-5", "label": "claude-sonnet-4-5", "vision": True},
        {"id": "claude-haiku-4-5", "label": "claude-haiku-4-5", "vision": True},
        {"id": "claude-opus-4-1", "label": "claude-opus-4-1", "vision": True},
    ],
    "gemini": [
        {"id": "gemini-2.5-flash", "label": "gemini-2.5-flash", "vision": True},
        {"id": "gemini-2.5-pro", "label": "gemini-2.5-pro", "vision": True},
        {"id": "gemini-2.0-flash", "label": "gemini-2.0-flash", "vision": True},
    ],
}


def _dedupe(items: list[dict], current_model: str = "") -> list[dict]:
    seen: set[str] = set()
    out: list[dict] = []
    for item in items:
        mid = str(item.get("id") or "").strip()
        if not mid or mid in seen:
            continue
        seen.add(mid)
        out.append({
            "id": mid,
            "label": str(item.get("label") or mid),
            "vision": bool(item.get("vision", False)),
            "source": str(item.get("source") or "preset"),
        })
    if current_model and current_model not in seen:
        out.insert(0, {"id": current_model, "label": f"{current_model}（当前配置）", "vision": True, "source": "current"})
    return out


async def _discover_codex(config: dict) -> tuple[list[dict], str]:
    provider = CodexAppServerProvider({**config, "timeout": 10})
    try:
        async with asyncio.timeout(10), provider._connect() as (rpc, _):
            result = await rpc.request("model/list", {})
        data = result.get("data") if isinstance(result, dict) else []
        models: list[dict] = []
        for entry in data or []:
            if not isinstance(entry, dict):
                continue
            mid = str(entry.get("id") or entry.get("model") or "").strip()
            if not mid or entry.get("hidden"):
                continue
            display = str(entry.get("displayName") or mid).strip()
            modalities = entry.get("inputModalities") or []
            vision = isinstance(modalities, list) and "image" in modalities
            label = f"{mid} · {display}" if display and display.lower() != mid.lower() else mid
            if vision:
                label += " [视觉]"
            models.append({"id": mid, "label": label, "vision": vision, "source": "live"})
        if models:
            # Prefer gpt-6-luna at the very top, then other luna models, then newest models descending.
            models.sort(key=lambda item: (
                0 if item["id"] == "gpt-6-luna" else 1 if "luna" in item["id"].lower() else 2,
                item["id"],
            ))
            return models, f"已从本机 Codex 实时获取 {len(models)} 个可用模型。"
        return [], "本机 Codex 未返回模型列表，显示内置推荐模型。"
    except Exception as error:
        return [], f"实时拉取 Codex 模型失败（{error}），显示内置推荐模型。"
    finally:
        with suppress(Exception):
            await provider.aclose()


async def _discover_openai_compat(config: dict) -> tuple[list[dict], str]:
    base_url = str(config.get("base_url") or "https://api.openai.com/v1").strip()
    api_key = str(config.get("api_key") or "").strip()
    headers = {**API_HEADERS, **(config.get("headers") or {})}
    if api_key:
        headers.setdefault("Authorization", f"Bearer {api_key}")
    trust_env = not is_loopback_url(base_url)
    url = join_url(base_url, "/models")
    models: list[dict] = []
    try:
        async with httpx.AsyncClient(timeout=8.0, trust_env=trust_env) as client:
            resp = await client.get(url, headers=headers)
            if resp.status_code == 200:
                payload = resp.json()
                for entry in (payload.get("data") or []):
                    if isinstance(entry, dict) and entry.get("id"):
                        mid = str(entry["id"])
                        vision = any(tok in mid.lower() for tok in ("vision", "vl", "4o", "4.1", "gemini", "claude", "luna", "pixtral", "qwen2.5-vl", "llava"))
                        models.append({"id": mid, "label": mid, "vision": vision, "source": "live"})
            # Ollama native tags fallback when /v1/models is empty or unavailable.
            if not models and is_loopback_url(base_url):
                parsed = urlsplit(base_url)
                tags_url = f"{parsed.scheme}://{parsed.netloc}/api/tags"
                tags = await client.get(tags_url)
                if tags.status_code == 200:
                    for entry in (tags.json().get("models") or []):
                        if isinstance(entry, dict) and entry.get("name"):
                            mid = str(entry["name"])
                            vision = any(tok in mid.lower() for tok in ("vl", "vision", "llava", "gemma3", "minicpm-v"))
                            models.append({"id": mid, "label": mid, "vision": vision, "source": "live"})
        if models:
            models.sort(key=lambda item: item["id"])
            return models[:120], f"已从服务端实时获取 {len(models)} 个模型。"
        return [], "未能从 /models 拉取列表（可能未填 API Key 或服务端未开放该接口），显示常用模型。"
    except Exception as error:
        return [], f"拉取模型列表失败（{error}），显示常用模型。"


async def _discover_anthropic(config: dict) -> tuple[list[dict], str]:
    api_key = str(config.get("api_key") or "").strip()
    if not api_key:
        return [], "填写 API Key 后可实时拉取，当前显示常用 Claude 模型。"
    base_url = str(config.get("base_url") or "https://api.anthropic.com").strip()
    headers = {
        **API_HEADERS,
        "x-api-key": api_key,
        "anthropic-version": str(config.get("anthropic_version") or "2023-06-01"),
    }
    try:
        async with httpx.AsyncClient(timeout=8.0, trust_env=not is_loopback_url(base_url)) as client:
            resp = await client.get(join_url(base_url, "/v1/models"), headers=headers)
            if resp.status_code == 200:
                models = [
                    {
                        "id": str(item["id"]),
                        "label": str(item.get("display_name") or item["id"]),
                        "vision": True,
                        "source": "live",
                    }
                    for item in (resp.json().get("data") or [])
                    if isinstance(item, dict) and item.get("id")
                ]
                if models:
                    return models, f"已从 Anthropic 实时获取 {len(models)} 个模型。"
        return [], "未能从 Anthropic 拉取模型，显示内置常用模型。"
    except Exception as error:
        return [], f"拉取 Anthropic 模型失败（{error}），显示内置常用模型。"


async def _discover_gemini(config: dict) -> tuple[list[dict], str]:
    api_key = str(config.get("api_key") or "").strip()
    if not api_key:
        return [], "填写 API Key 后可实时拉取，当前显示常用 Gemini 模型。"
    base_url = str(config.get("base_url") or "https://generativelanguage.googleapis.com").strip()
    url = join_url(base_url, "/v1beta/models")
    try:
        async with httpx.AsyncClient(timeout=8.0, trust_env=not is_loopback_url(base_url)) as client:
            resp = await client.get(url, params={"key": api_key}, headers=API_HEADERS)
            if resp.status_code == 200:
                models = []
                for item in (resp.json().get("models") or []):
                    if not isinstance(item, dict):
                        continue
                    methods = item.get("supportedGenerationMethods") or []
                    if "generateContent" not in methods:
                        continue
                    mid = str(item.get("name") or "").removeprefix("models/")
                    if not mid:
                        continue
                    models.append({
                        "id": mid,
                        "label": f"{mid} · {item['displayName']}" if item.get("displayName") else mid,
                        "vision": True,
                        "source": "live",
                    })
                if models:
                    return models[:80], f"已从 Gemini 实时获取 {len(models)} 个模型。"
        return [], "未能从 Gemini 拉取模型，显示内置常用模型。"
    except Exception as error:
        return [], f"拉取 Gemini 模型失败（{error}），显示内置常用模型。"


_MODEL_CACHE: dict[tuple[str, str, str, str], tuple[float, list[dict], str]] = {}
_CACHE_TTL = 120.0


async def discover_models(kind: str, config: dict | None = None, *, refresh: bool = False) -> dict:
    cfg = config or {}
    current = str(cfg.get("model") or "").strip()
    cache_key = (
        kind,
        str(cfg.get("binary") or ""),
        str(cfg.get("base_url") or ""),
        sha256(str(cfg.get("api_key") or "").encode()).hexdigest()[:12],
    )
    now = time.monotonic()
    cached = _MODEL_CACHE.get(cache_key)
    if not refresh and cached and now - cached[0] < _CACHE_TTL:
        live_models, message = cached[1], cached[2]
    else:
        live_models = []
        message = "显示内置推荐模型，也可手动输入任意模型名。"
        if kind in {"codex_app_server", "codex_exec", "codex_mcp"}:
            live_models, message = await _discover_codex(cfg)
        elif kind == "openai_compat":
            live_models, message = await _discover_openai_compat(cfg)
        elif kind == "anthropic":
            live_models, message = await _discover_anthropic(cfg)
        elif kind == "gemini":
            live_models, message = await _discover_gemini(cfg)
        if live_models:
            _MODEL_CACHE[cache_key] = (now, live_models, message)

    presets = [{**item, "source": "preset"} for item in CURATED_MODELS.get(kind, [])]
    merged = _dedupe(live_models + presets, current_model=current) if live_models else _dedupe(presets, current_model=current)
    return {"models": merged, "live": bool(live_models), "message": message}
