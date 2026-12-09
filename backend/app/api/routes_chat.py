import asyncio
from contextlib import suppress
import json
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from ..providers.api_common import normalize_chat_messages
from ..providers.base import ProviderError
from ..tools.qa_chat import CitationStream, retrieve
from .routes_docs import require_document
from .routes_jobs import choose_provider
from .routes_providers import build_provider, require_profile, with_model_override


router = APIRouter(prefix="/api/tools", tags=["paper chat"])
MAX_CHAT_CONTEXT_CHARS = 9000


class ChatMessage(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=6000)


class ChatRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    doc_id: str = Field(min_length=1)
    question: str = Field(min_length=1, max_length=3500)
    provider_id: str | None = None
    model: str | None = Field(default=None, max_length=120)
    messages: list[ChatMessage] = Field(default_factory=list, max_length=8)


def _event(name: str, payload: dict) -> str:
    return f"event: {name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


@router.post("/chat")
async def paper_chat(request: Request, body: ChatRequest):
    db = request.app.state.database
    doc = await require_document(db, body.doc_id)
    if doc["status"] != "parsed":
        raise HTTPException(409, "Wait for the paper to finish parsing.")
    async with db.connect() as conn:
        rows = await conn.execute_fetchall(
            """SELECT id, page_no, block_type, section_path, source_text, source_md, translated_md
               FROM blocks WHERE doc_id = ? AND block_type NOT IN ('header_footer', 'figure')
               ORDER BY page_no, order_idx""", (body.doc_id,),
        )
    passages = await asyncio.to_thread(retrieve, [dict(row) for row in rows], body.question)
    if not passages:
        raise HTTPException(422, "This paper has no searchable text. Try hybrid OCR for scanned pages.")
    profile = await require_profile(db, await choose_provider(db, body.provider_id), include_secrets=True)
    try:
        provider = build_provider(with_model_override(profile, body.model))
    except (ValueError, TypeError, ProviderError) as error:
        raise HTTPException(422, f"The selected provider could not be configured: {error}") from error

    evidence = {}
    parts = []
    used = 0
    for excerpt in passages:
        chunk = excerpt.for_prompt()
        if parts and used + len(chunk) > MAX_CHAT_CONTEXT_CHARS:
            break
        evidence.setdefault(excerpt.page, excerpt.block_id)
        parts.append(chunk)
        used += len(chunk) + 2
    context = "\n\n".join(parts)
    raw_messages = [message.model_dump() for message in body.messages[-6:]]
    raw_messages.append({
        "role": "user",
        "content": body.question + "\n\nAnswer in the language of the question. "
        "Use [p.X] for citations and cite only page numbers shown in the supplied excerpts.",
    })
    messages = normalize_chat_messages(raw_messages)

    async def answer():
        citations = CitationStream(set(evidence))
        length = 0
        emitted = False
        try:
            async with asyncio.timeout(max(120, int(getattr(provider, "timeout", 120) or 120))):
                async for fragment in provider.stream_chat(messages, context):
                    if await request.is_disconnected():
                        return
                    length += len(fragment)
                    if length > 20_000:
                        raise ProviderError("The answer exceeded the local reader's output limit.")
                    if text := citations.feed(fragment):
                        emitted |= bool(text.strip())
                        yield _event("chunk", {"text": text})
                if tail := citations.feed("", final=True):
                    emitted |= bool(tail.strip())
                    yield _event("chunk", {"text": tail})
            if not emitted:
                yield _event("error", {"message": "The provider returned an empty answer."})
                return
            yield _event("done", {
                "citations": [{"page": page, "block_id": evidence[page]} for page in sorted(citations.found)],
            })
        except TimeoutError:
            yield _event("error", {"message": "The provider timed out before completing the answer."})
        except ProviderError as error:
            yield _event("error", {"message": str(error)})
        except Exception as error:
            yield _event("error", {"message": f"The provider could not complete the answer: {error}"})
        finally:
            with suppress(Exception):
                await provider.aclose()

    return StreamingResponse(
        answer(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
