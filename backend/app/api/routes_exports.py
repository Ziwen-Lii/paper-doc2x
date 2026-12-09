import asyncio
from pathlib import Path
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel
from starlette.background import BackgroundTask

from ..db.models import block_record, document_record
from ..exporters.common import ExportSource

router = APIRouter(prefix="/api/docs", tags=["exports"])
ExportFormat = Literal[
    "pdf_layout", "pdf_interleaved", "pdf_sidebyside", "pdf_xelatex",
    "markdown_zip", "latex_zip", "docx", "xlsx",
]


class ExportRequest(BaseModel):
    format: ExportFormat
    bilingual: bool = True


FORMAT_INFO = {
    "pdf_layout": ("-中文排版.pdf", "application/pdf"),
    "pdf_interleaved": ("-逐页对照.pdf", "application/pdf"),
    "pdf_sidebyside": ("-左右对照.pdf", "application/pdf"),
    "pdf_xelatex": ("-双语对照.pdf", "application/pdf"),
    "markdown_zip": ("-Markdown.zip", "application/zip"),
    "latex_zip": ("-LaTeX.zip", "application/zip"),
    "docx": ("-论文译稿.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    "xlsx": ("-论文表格.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
}


def export_file(format: ExportFormat, source: ExportSource, destination: Path):
    from ..exporters.docx_export import export_docx
    from ..exporters.latex_zip import export_latex, export_reflowed
    from ..exporters.markdown_zip import export_markdown
    from ..exporters.pdf_bilingual import export_interleaved, export_side_by_side
    from ..exporters.pdf_layout import export_layout
    from ..exporters.xlsx_export import export_xlsx

    writer = {
        "pdf_layout": export_layout,
        "pdf_interleaved": export_interleaved,
        "pdf_sidebyside": export_side_by_side,
        "pdf_xelatex": export_reflowed,
        "markdown_zip": export_markdown,
        "latex_zip": export_latex,
        "docx": export_docx,
        "xlsx": export_xlsx,
    }[format]
    writer(source, destination)


async def load_source(database, doc_id: str, bilingual: bool) -> ExportSource:
    async with database.connect() as connection:
        await connection.execute("BEGIN")
        doc = await (await connection.execute("SELECT * FROM documents WHERE id = ?", (doc_id,))).fetchone()
        if doc is None:
            raise HTTPException(404, "Document not found")
        if doc["status"] != "parsed":
            raise HTTPException(409, "Wait for the paper to finish parsing")
        rows = await connection.execute_fetchall(
            "SELECT * FROM blocks WHERE doc_id = ? ORDER BY page_no, order_idx", (doc_id,)
        )

    blocks = [block_record(row) for row in rows]
    for block in blocks:
        if block["block_type"] == "reference" and block.get("status") == "skipped":
            block["translated_md"] = ""
    return ExportSource(document_record(doc), database.document_dir(doc_id) / "source.pdf", blocks, bilingual)


@router.post("/{doc_id}/export")
async def export_document(request: Request, doc_id: str, body: ExportRequest):
    database = request.app.state.database
    bilingual = True if body.format == "pdf_xelatex" else body.bilingual
    source = await load_source(database, doc_id, bilingual)
    if not source.source_pdf.is_file() and body.format in {"pdf_layout", "pdf_interleaved", "pdf_sidebyside"}:
        raise HTTPException(404, "Original PDF file is missing")
    suffix, media_type = FORMAT_INFO[body.format]
    if body.format == "latex_zip" and not source.bilingual:
        suffix = "-LaTeX-中文.zip"
    name = Path(source.document["filename"]).stem + suffix
    directory = database.document_dir(doc_id) / "exports"
    directory.mkdir(exist_ok=True)
    destination = directory / f"{uuid4().hex}{Path(name).suffix}"
    try:
        if body.format in {"pdf_layout", "pdf_interleaved", "pdf_sidebyside"}:
            await request.app.state.document_parser.run_pdf(export_file, body.format, source, destination)
        else:
            await asyncio.to_thread(export_file, body.format, source, destination)
        if not destination.is_file():
            raise RuntimeError("The export did not produce a file.")
    except (OSError, ValueError, RuntimeError) as error:
        destination.unlink(missing_ok=True)
        raise HTTPException(422, f"Export failed. {error}") from error
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
    return FileResponse(
        destination,
        filename=name,
        media_type=media_type,
        background=BackgroundTask(destination.unlink, missing_ok=True),
    )
