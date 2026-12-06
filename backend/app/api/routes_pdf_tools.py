from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from ..tools.pdf_toolbox import extract_pages, merge_pdfs, split_pdf
from .routes_docs import require_document

router = APIRouter(prefix="/api/tools/pdf", tags=["PDF toolbox"])


class ExtractRequest(BaseModel):
    doc_id: str
    pages: list[int] = Field(min_length=1)


class SplitRequest(BaseModel):
    doc_id: str
    ranges: list[tuple[int, int]] = Field(default_factory=list)


class MergeRequest(BaseModel):
    doc_ids: list[str] = Field(min_length=2)


async def source_for(request: Request, doc_id: str) -> tuple[Path, str]:
    database = request.app.state.database
    document = await require_document(database, doc_id)
    return database.document_dir(doc_id) / "source.pdf", Path(document["filename"]).stem


async def run_download(request: Request, name: str, media_type: str, function, *args):
    temporary = TemporaryDirectory(prefix="paper-doc2x-tool-")
    destination = Path(temporary.name) / f"result{Path(name).suffix}"
    try:
        await request.app.state.document_parser.run_pdf(function, *args, destination)
    except ValueError as error:
        temporary.cleanup()
        raise HTTPException(400, str(error)) from error
    except (OSError, RuntimeError) as error:
        temporary.cleanup()
        raise HTTPException(422, f"PDF operation failed. {error}") from error
    return FileResponse(
        destination, media_type=media_type, filename=name, background=BackgroundTask(temporary.cleanup),
    )


@router.post("/extract")
async def extract(request: Request, body: ExtractRequest):
    source, title = await source_for(request, body.doc_id)
    return await run_download(request, title + "-提取.pdf", "application/pdf", extract_pages, source, body.pages)


@router.post("/split")
async def split(request: Request, body: SplitRequest):
    source, title = await source_for(request, body.doc_id)
    return await run_download(request, title + "-拆分.zip", "application/zip", split_pdf, source, body.ranges)


@router.post("/merge")
async def merge(request: Request, body: MergeRequest):
    sources = [(await source_for(request, doc_id))[0] for doc_id in body.doc_ids]
    return await run_download(request, "合并文件.pdf", "application/pdf", merge_pdfs, sources)
