from typing import Annotated
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask
import pymupdf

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


def _parse_page_spec(spec: str, total: int) -> list[int]:
    pages: list[int] = []
    for part in spec.replace("，", ",").split(","):
        token = part.strip()
        if not token:
            continue
        if "-" in token or "–" in token or "—" in token:
            bounds = token.replace("–", "-").replace("—", "-").split("-", 1)
            if len(bounds) != 2 or not bounds[0].strip().isdigit() or not bounds[1].strip().isdigit():
                raise ValueError("Invalid page range expression.")
            start, end = int(bounds[0].strip()), int(bounds[1].strip())
            if start < 1 or end < start or end > total:
                raise ValueError(f"Choose pages between 1 and {total}.")
            pages.extend(range(start, end + 1))
        elif token.isdigit():
            page = int(token)
            if not 1 <= page <= total:
                raise ValueError(f"Choose pages between 1 and {total}.")
            pages.append(page)
        else:
            raise ValueError("Invalid page number expression.")
    if not pages:
        raise ValueError("Specify at least one page.")
    return pages


def _parse_range_spec(spec: str, total: int) -> list[tuple[int, int]]:
    if not spec.strip():
        return []
    ranges: list[tuple[int, int]] = []
    for part in spec.replace("，", ",").split(","):
        token = part.strip()
        if not token:
            continue
        if "-" in token or "–" in token or "—" in token:
            bounds = token.replace("–", "-").replace("—", "-").split("-", 1)
            if len(bounds) != 2 or not bounds[0].strip().isdigit() or not bounds[1].strip().isdigit():
                raise ValueError("Invalid range expression.")
            start, end = int(bounds[0].strip()), int(bounds[1].strip())
        elif token.isdigit():
            start = end = int(token)
        else:
            raise ValueError("Invalid range expression.")
        if start < 1 or end < start or end > total:
            raise ValueError(f"Choose ranges between 1 and {total}.")
        ranges.append((start, end))
    return ranges


def _save_upload_pdf(upload: UploadFile, target: Path) -> int:
    with target.open("wb") as out:
        while chunk := upload.file.read(1024 * 1024):
            out.write(chunk)
    with pymupdf.open(target) as pdf:
        if not pdf.is_pdf or pdf.needs_pass or pdf.page_count < 1:
            raise ValueError("Upload a readable, unencrypted PDF.")
        return pdf.page_count


async def source_for(request: Request, doc_id: str) -> tuple[Path, str]:
    database = request.app.state.database
    document = await require_document(database, doc_id)
    source = database.document_dir(doc_id) / "source.pdf"
    if not source.is_file():
        raise HTTPException(404, "Original PDF file is missing.")
    return source, Path(document["filename"]).stem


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
    except BaseException:
        temporary.cleanup()
        raise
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


@router.post("/direct-extract")
async def direct_extract(
    request: Request,
    file: Annotated[UploadFile, File()],
    pages: Annotated[str, Form()] = "",
):
    temporary = TemporaryDirectory(prefix="paper-doc2x-tool-")
    root = Path(temporary.name)
    source = root / "input.pdf"
    destination = root / "extracted.pdf"
    stem = Path(file.filename or "document.pdf").stem
    try:
        total = await request.app.state.document_parser.run_pdf(_save_upload_pdf, file, source)
        parsed = _parse_page_spec(pages, total)
        await request.app.state.document_parser.run_pdf(extract_pages, source, parsed, destination)
    except (ValueError, pymupdf.FileDataError, pymupdf.EmptyFileError) as error:
        temporary.cleanup()
        raise HTTPException(400, str(error)) from error
    except (OSError, RuntimeError) as error:
        temporary.cleanup()
        raise HTTPException(422, f"PDF operation failed. {error}") from error
    except BaseException:
        temporary.cleanup()
        raise
    return FileResponse(
        destination, media_type="application/pdf", filename=f"{stem}-提取.pdf",
        background=BackgroundTask(temporary.cleanup),
    )


@router.post("/direct-split")
async def direct_split(
    request: Request,
    file: Annotated[UploadFile, File()],
    ranges: Annotated[str, Form()] = "",
):
    temporary = TemporaryDirectory(prefix="paper-doc2x-tool-")
    root = Path(temporary.name)
    source = root / "input.pdf"
    destination = root / "split.zip"
    stem = Path(file.filename or "document.pdf").stem
    try:
        total = await request.app.state.document_parser.run_pdf(_save_upload_pdf, file, source)
        parsed = _parse_range_spec(ranges, total)
        await request.app.state.document_parser.run_pdf(split_pdf, source, parsed, destination)
    except (ValueError, pymupdf.FileDataError, pymupdf.EmptyFileError) as error:
        temporary.cleanup()
        raise HTTPException(400, str(error)) from error
    except (OSError, RuntimeError) as error:
        temporary.cleanup()
        raise HTTPException(422, f"PDF operation failed. {error}") from error
    except BaseException:
        temporary.cleanup()
        raise
    return FileResponse(
        destination, media_type="application/zip", filename=f"{stem}-拆分.zip",
        background=BackgroundTask(temporary.cleanup),
    )


@router.post("/direct-merge")
async def direct_merge(request: Request, files: Annotated[list[UploadFile], File()]):
    if len(files) < 2:
        raise HTTPException(400, "Upload at least two PDF files to merge.")
    temporary = TemporaryDirectory(prefix="paper-doc2x-tool-")
    root = Path(temporary.name)
    destination = root / "merged.pdf"
    sources: list[Path] = []
    try:
        for index, upload in enumerate(files):
            item_path = root / f"part_{index:03d}.pdf"
            await request.app.state.document_parser.run_pdf(_save_upload_pdf, upload, item_path)
            sources.append(item_path)
        await request.app.state.document_parser.run_pdf(merge_pdfs, sources, destination)
    except (ValueError, pymupdf.FileDataError, pymupdf.EmptyFileError) as error:
        temporary.cleanup()
        raise HTTPException(400, str(error)) from error
    except (OSError, RuntimeError) as error:
        temporary.cleanup()
        raise HTTPException(422, f"PDF operation failed. {error}") from error
    except BaseException:
        temporary.cleanup()
        raise
    return FileResponse(
        destination, media_type="application/pdf", filename="合并文件.pdf",
        background=BackgroundTask(temporary.cleanup),
    )
