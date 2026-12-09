import csv
from io import StringIO
from typing import Literal
from uuid import uuid4
import json

from fastapi import APIRouter, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from ..providers.base import ProviderError
from .routes_docs import require_document
from .routes_jobs import choose_provider

router = APIRouter(prefix="/api/docs/{doc_id}/glossary", tags=["glossary"])
CSV_FIELDS = ["source_term", "target_term", "category", "locked"]


class Term(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    source_term: str = Field(min_length=1, max_length=400)
    target_term: str = Field(min_length=1, max_length=400)
    category: str = Field(default="general", max_length=80)
    locked: bool = True


def normalize_term(data: dict) -> Term:
    cleaned = {
        key: value.strip() if isinstance(value, str) else value
        for key, value in data.items()
        if key in CSV_FIELDS and value not in (None, "")
    }
    return Term.model_validate(cleaned)


async def glossary_rows(database, doc_id: str) -> list[dict]:
    async with database.connect() as connection:
        rows = await connection.execute_fetchall(
            """SELECT * FROM glossary_terms WHERE doc_id = ? OR doc_id IS NULL
               ORDER BY doc_id IS NULL, source_term COLLATE NOCASE, id""", (doc_id,)
        )
    return [{**dict(row), "locked": bool(row["locked"])} for row in rows]


@router.get("")
async def get_glossary(request: Request, doc_id: str):
    database = request.app.state.database
    await require_document(database, doc_id)
    return await glossary_rows(database, doc_id)


async def write_terms(database, doc_id: str, terms: list[Term]) -> list[str]:
    async def _write(connection):
        ids = []
        for term in terms:
            row = await (await connection.execute(
                "SELECT id FROM glossary_terms WHERE doc_id = ? AND source_term = ?", (doc_id, term.source_term)
            )).fetchone()
            term_id = row["id"] if row else uuid4().hex
            values = (term.target_term, term.category, term.locked)
            if row:
                await connection.execute(
                    "UPDATE glossary_terms SET target_term = ?, category = ?, locked = ? WHERE id = ?",
                    (*values, term_id),
                )
            else:
                await connection.execute(
                    """INSERT INTO glossary_terms (id, doc_id, source_term, target_term, category, locked)
                       VALUES (?, ?, ?, ?, ?, ?)""", (term_id, doc_id, term.source_term, *values)
                )
            ids.append(term_id)
        return ids

    return await database.run_write(_write)


@router.post("", status_code=201)
async def add_term(request: Request, doc_id: str, body: Term):
    database = request.app.state.database
    await require_document(database, doc_id)
    term = body
    (term_id,) = await write_terms(database, doc_id, [term])
    return {**term.model_dump(), "id": term_id, "doc_id": doc_id}


@router.put("/{term_id}")
async def update_term(request: Request, doc_id: str, term_id: str, body: Term):
    database = request.app.state.database
    term = body

    async def _update(connection):
        existing = await connection.execute_fetchall(
            "SELECT 1 FROM glossary_terms WHERE doc_id = ? AND source_term = ? AND id <> ?",
            (doc_id, term.source_term, term_id),
        )
        if existing:
            raise HTTPException(409, "This term is already in the glossary.")
        updated = await connection.execute(
            """UPDATE glossary_terms SET source_term = ?, target_term = ?, category = ?, locked = ?
               WHERE doc_id = ? AND id = ?""",
            (term.source_term, term.target_term, term.category, term.locked, doc_id, term_id),
        )
        if not updated.rowcount:
            global_row = await (await connection.execute(
                "SELECT 1 FROM glossary_terms WHERE doc_id IS NULL AND id = ?", (term_id,)
            )).fetchone()
            if global_row:
                raise HTTPException(403, "Global glossary terms cannot be modified from a single paper.")
            raise HTTPException(404, "Glossary term not found")

    await database.run_write(_update)
    return {**term.model_dump(), "id": term_id, "doc_id": doc_id}


@router.delete("/{term_id}", status_code=204)
async def delete_term(request: Request, doc_id: str, term_id: str):
    async def _delete(connection):
        result = await connection.execute("DELETE FROM glossary_terms WHERE doc_id = ? AND id = ?", (doc_id, term_id))
        if not result.rowcount:
            global_row = await (await connection.execute(
                "SELECT 1 FROM glossary_terms WHERE doc_id IS NULL AND id = ?", (term_id,)
            )).fetchone()
            if global_row:
                raise HTTPException(403, "Global glossary terms cannot be deleted from a single paper.")
            raise HTTPException(404, "Glossary term not found")

    await request.app.state.database.run_write(_delete)


@router.post("/import", status_code=201)
async def import_glossary(request: Request, doc_id: str, file: UploadFile):
    database = request.app.state.database
    await require_document(database, doc_id)
    try:
        text = (await file.read()).decode("utf-8-sig")
        if (file.filename or "").lower().endswith(".json"):
            rows = json.loads(text)
        else:
            rows = list(csv.DictReader(StringIO(text)))
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError("Provide a list of term records.")
        terms = [normalize_term(row) for row in rows]
    except (ValueError, csv.Error) as error:
        raise HTTPException(400, "Use UTF-8 CSV or JSON with source_term and target_term.") from error
    return {"imported": len(await write_terms(database, doc_id, terms))}


@router.get("/export")
async def export_glossary(request: Request, doc_id: str, format: Literal["csv", "json"] = "csv"):
    database = request.app.state.database
    await require_document(database, doc_id)
    records = [{key: term[key] for key in CSV_FIELDS} for term in await glossary_rows(database, doc_id)]
    headers = {"Content-Disposition": f'attachment; filename="glossary.{format}"'}
    if format == "json":
        return JSONResponse(records, headers=headers)
    buffer = StringIO()
    writer = csv.DictWriter(buffer, fieldnames=CSV_FIELDS)
    writer.writeheader()
    writer.writerows(records)
    return Response(buffer.getvalue().encode("utf-8-sig"), media_type="text/csv", headers=headers)


@router.post("/extract")
async def extract_glossary(request: Request, doc_id: str, provider_id: str | None = None):
    database = request.app.state.database
    await require_document(database, doc_id)
    selected = await choose_provider(database, provider_id)
    try:
        return await request.app.state.job_runner.extract_glossary(doc_id, selected)
    except (ProviderError, TimeoutError, RuntimeError, ValueError) as error:
        raise HTTPException(422, f"Glossary extraction failed: {error}") from error
