import json
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ..db.models import block_record, utcnow
from ..translator.job_runner import JobError
from ..translator.validator import TranslationValidationError, validate_placeholders
from .routes_docs import require_document
from .routes_providers import require_profile

router = APIRouter(prefix="/api", tags=["translation"])
Action = Literal["pause", "resume", "cancel", "retry-failed"]


class JobRequest(BaseModel):
    page_start: int = Field(default=1, ge=1)
    page_end: int | None = Field(default=None, ge=1)
    provider_id: str | None = None
    model: str | None = Field(default=None, max_length=120)
    style_preset: str = Field(default="academic_fluent", min_length=1, max_length=100)
    skip_references: bool = True
    pre_analyze: bool = True


class BlockEdit(BaseModel):
    translated_md: str | None = None
    status: Literal["pending", "skipped", "edited"] | None = None


class RetranslationRequest(BaseModel):
    provider_id: str | None = None
    model: str | None = Field(default=None, max_length=120)
    style_preset: str = Field(default="academic_fluent", min_length=1, max_length=100)
    instruction: str = Field(default="", max_length=4000)


async def choose_provider(database, requested: str | None) -> str:
    if requested:
        return (await require_profile(database, requested))["id"]
    async with database.connect() as connection:
        row = await (await connection.execute(
            "SELECT id FROM provider_profiles ORDER BY is_default DESC, created_at, id LIMIT 1"
        )).fetchone()
    if row is None:
        raise HTTPException(400, "Add a translation provider in Settings.")
    return row["id"]


@router.post("/docs/{doc_id}/jobs", status_code=202)
async def start_job(request: Request, doc_id: str, body: JobRequest):
    database = request.app.state.database
    document = await require_document(database, doc_id)
    provider_id = await choose_provider(database, body.provider_id)
    return await request.app.state.job_runner.create_job(
        doc_id, body.page_start, body.page_end or document["page_count"], provider_id,
        body.style_preset, body.skip_references, pre_analyze=body.pre_analyze, model_override=body.model,
    )


@router.get("/docs/{doc_id}/jobs")
async def document_jobs(request: Request, doc_id: str):
    database = request.app.state.database
    await require_document(database, doc_id)
    async with database.connect() as connection:
        rows = await connection.execute_fetchall(
            """SELECT j.*, o.block_id, o.instruction, o.model_override
               FROM translation_jobs j
               LEFT JOIN translation_job_options o ON o.job_id = j.id
               WHERE j.doc_id = ?
               ORDER BY j.created_at DESC, j.id""",
            (doc_id,),
        )
    return [dict(row) for row in rows]


@router.get("/jobs/{job_id}")
async def get_job(request: Request, job_id: str):
    job = await request.app.state.job_runner.get_job(job_id)
    if not job:
        raise HTTPException(404, "Translation job not found")
    return job


@router.post("/jobs/{job_id}/{action}")
async def control_job(request: Request, job_id: str, action: Action):
    return await request.app.state.job_runner.control(job_id, action)


@router.get("/jobs/{job_id}/events")
async def job_events(request: Request, job_id: str):
    runner = request.app.state.job_runner
    if not await runner.get_job(job_id):
        raise HTTPException(404, "Translation job not found")

    async def events():
        try:
            async for name, payload in runner.events(job_id):
                if await request.is_disconnected():
                    break
                yield f"event: {name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
        except JobError as error:
            yield f"event: error\ndata: {json.dumps({'message': error.detail}, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    )


@router.patch("/blocks/{block_id}")
async def edit_block(request: Request, block_id: str, body: BlockEdit):
    if body.translated_md is None and body.status is None:
        raise HTTPException(400, "Supply translated text or a block status.")

    async def _update(connection):
        row = await (await connection.execute("SELECT * FROM blocks WHERE id = ?", (block_id,))).fetchone()
        if row is None:
            raise HTTPException(404, "Block not found")
        block = block_record(row)
        translated = body.translated_md if body.translated_md is not None else block["translated_md"]
        if body.translated_md:
            try:
                validate_placeholders(block["source_md"], translated)
            except TranslationValidationError as error:
                raise HTTPException(422, str(error)) from error
        status = body.status or ("edited" if translated.strip() else "pending")
        if status == "edited" and not translated.strip():
            raise HTTPException(422, "Translated text cannot be empty when status is edited.")
        now = utcnow()
        await connection.execute(
            "UPDATE blocks SET translated_md = ?, status = ?, error_msg = NULL, updated_at = ? WHERE id = ?",
            (translated, status, now, block_id),
        )
        return {**block, "translated_md": translated, "status": status, "error_msg": None, "updated_at": now}

    return await request.app.state.database.run_write(_update)


@router.post("/blocks/{block_id}/retranslate", status_code=202)
async def retranslate_block(request: Request, block_id: str, body: RetranslationRequest | None = None):
    body = body or RetranslationRequest()
    database = request.app.state.database
    async with database.connect() as connection:
        row = await (await connection.execute(
            "SELECT doc_id, page_no FROM blocks WHERE id = ?", (block_id,)
        )).fetchone()
    if row is None:
        raise HTTPException(404, "Block not found")
    provider_id = await choose_provider(database, body.provider_id)
    return await request.app.state.job_runner.create_job(
        row["doc_id"], row["page_no"], row["page_no"], provider_id, body.style_preset,
        False, pre_analyze=False, block_id=block_id, instruction=body.instruction, model_override=body.model,
    )


async def job_error_handler(_: Request, error: JobError):
    from fastapi.responses import JSONResponse

    return JSONResponse(status_code=error.status_code, content={"detail": error.detail})
