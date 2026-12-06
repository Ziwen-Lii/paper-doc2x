import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from hashlib import sha256
from itertools import islice
import json
from pathlib import Path
import shutil
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
import pymupdf

from ..config import MAX_PAGES
from ..db.database import Database
from ..db.models import block_record, block_row, document_record, utcnow
from ..parser.pdf_pipeline import parse_pdf

router = APIRouter(prefix="/api/docs", tags=["documents"])
ParseMode = Literal["fast_native", "hybrid_ocr", "vision_vlm"]

INSERT_BLOCK = """
    INSERT INTO blocks (
        id, doc_id, page_no, order_idx, col_idx, bbox_json, block_type, section_path,
        source_text, source_md, placeholders_json, asset_path, merge_group_id,
        merge_part, status, table_json, caption_of, updated_at
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""


def save_and_inspect(source, destination: Path) -> tuple[str, int, str, dict]:
    digest = sha256()
    with destination.open("xb") as output:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
            output.write(chunk)

    try:
        with pymupdf.open(destination) as pdf:
            if not pdf.is_pdf or pdf.needs_pass or pdf.page_count < 1:
                raise ValueError("Upload a readable, unencrypted PDF")
            if pdf.page_count > MAX_PAGES:
                raise ValueError("Maximum supported length is 100 pages")
            metadata = pdf.metadata or {}
            title = metadata.get("title", "").strip()
            toc = [
                {"level": level, "title": name, "page_no": page}
                for level, name, page in pdf.get_toc()
                if 1 <= page <= pdf.page_count
            ]
            return digest.hexdigest(), pdf.page_count, title, {
                "authors": metadata.get("author", ""),
                "toc": toc,
            }
    except (pymupdf.FileDataError, pymupdf.EmptyFileError) as error:
        raise ValueError("Upload a readable, unencrypted PDF") from error


class DocumentParser:
    def __init__(self, database: Database):
        self.database = database
        self.tasks: dict[str, asyncio.Task] = {}
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pdf-parser")
        self.parse_slot = asyncio.Lock()

    def start(self, doc_id: str, mode: ParseMode):
        if doc_id in self.tasks:
            return
        self.tasks[doc_id] = asyncio.create_task(self.run(doc_id, mode))
        self.tasks[doc_id].add_done_callback(lambda _: self.tasks.pop(doc_id, None))

    async def run_pdf(self, function, *args):
        loop = asyncio.get_running_loop()
        operation = loop.run_in_executor(self.executor, function, *args)
        try:
            return await asyncio.shield(operation)
        except asyncio.CancelledError:
            await asyncio.gather(operation, return_exceptions=True)
            raise

    async def restart_incomplete(self):
        async with self.database.connect() as connection:
            rows = await connection.execute_fetchall(
                "SELECT id, parse_mode FROM documents WHERE status IN ('uploaded', 'parsing')"
            )
        for row in rows:
            self.start(row["id"], row["parse_mode"])

    async def cancel(self, doc_id: str):
        task = self.tasks.get(doc_id)
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def close(self):
        tasks = list(self.tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.executor.shutdown(cancel_futures=True)

    async def run(self, doc_id: str, mode: ParseMode):
        async with self.parse_slot:
            try:
                await self.parse(doc_id, mode)
            except Exception as error:
                async with self.database.connect() as connection:
                    row = await (await connection.execute(
                        "SELECT meta_json FROM documents WHERE id = ?", (doc_id,)
                    )).fetchone()
                    if row:
                        meta = json.loads(row["meta_json"])
                        meta["parse_error"] = str(error)
                        await connection.execute(
                            "UPDATE documents SET status = 'parse_failed', meta_json = ?, updated_at = ? WHERE id = ?",
                            (json.dumps(meta, ensure_ascii=False), utcnow(), doc_id),
                        )
                        await connection.commit()

    async def parse(self, doc_id: str, mode: ParseMode):
        directory = self.database.document_dir(doc_id)
        assets = directory / "assets"
        assets.mkdir(exist_ok=True)

        async with self.database.connect() as connection:
            await connection.execute("DELETE FROM blocks WHERE doc_id = ?", (doc_id,))
            await connection.execute("DELETE FROM pages WHERE doc_id = ?", (doc_id,))
            await connection.execute(
                "UPDATE documents SET status = 'parsing', updated_at = ? WHERE id = ?", (utcnow(), doc_id)
            )
            await connection.commit()

        pages = iter(parse_pdf(directory / "source.pdf", assets, mode))
        loop = asyncio.get_running_loop()
        try:
            while batch := await loop.run_in_executor(self.executor, lambda: list(islice(pages, 10))):
                now = utcnow()
                async with self.database.connect() as connection:
                    await connection.executemany(
                        "INSERT INTO pages (doc_id, page_no, width, height, rotation) VALUES (?, ?, ?, ?, ?)",
                        [(doc_id, p["page_no"], p["width"], p["height"], p.get("rotation", 0)) for p in batch],
                    )
                    await connection.executemany(
                        INSERT_BLOCK, [block_row(block, doc_id, now) for page in batch for block in page["blocks"]]
                    )
                    await connection.commit()
        finally:
            if close := getattr(pages, "close", None):
                await loop.run_in_executor(self.executor, close)

        async with self.database.connect() as connection:
            await connection.execute(
                "UPDATE documents SET status = 'parsed', updated_at = ? WHERE id = ?", (utcnow(), doc_id)
            )
            await connection.commit()


async def require_document(database: Database, doc_id: str) -> dict:
    async with database.connect() as connection:
        row = await (await connection.execute("SELECT * FROM documents WHERE id = ?", (doc_id,))).fetchone()
    if row is None:
        raise HTTPException(404, "Document not found")
    return document_record(row)


@router.post("/upload", status_code=202)
async def upload_document(
    request: Request,
    file: UploadFile,
    source_lang: Annotated[str, Form(min_length=1, max_length=40)] = "en",
    target_lang: Annotated[str, Form(min_length=1, max_length=40)] = "zh-CN",
    parse_mode: Annotated[ParseMode, Form()] = "fast_native",
):
    database = request.app.state.database
    doc_id = uuid4().hex
    directory = database.document_dir(doc_id)
    directory.mkdir(mode=0o700)
    filename = Path(file.filename or "paper.pdf").name
    stored = False
    pending_write = None
    try:
        fingerprint, count, title, meta = await request.app.state.document_parser.run_pdf(
            save_and_inspect, file.file, directory / "source.pdf"
        )

        async def persist_and_start():
            nonlocal stored
            now = utcnow()
            async with database.connect() as connection:
                await connection.execute(
                    """INSERT INTO documents (id, title, filename, file_hash, page_count, source_lang,
                       target_lang, parse_mode, meta_json, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (doc_id, title or Path(filename).stem, filename, fingerprint, count,
                     source_lang, target_lang, parse_mode, json.dumps(meta, ensure_ascii=False), now, now),
                )
                await connection.commit()
                stored = True
            request.app.state.document_parser.start(doc_id, parse_mode)

        pending_write = asyncio.create_task(persist_and_start())
        await asyncio.shield(pending_write)
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    finally:
        if pending_write and not pending_write.done():
            await asyncio.gather(pending_write, return_exceptions=True)
        if not stored:
            await asyncio.to_thread(shutil.rmtree, directory, True)
    return await require_document(database, doc_id)


@router.get("")
async def list_documents(request: Request):
    async with request.app.state.database.connect() as connection:
        rows = await connection.execute_fetchall("SELECT * FROM documents ORDER BY created_at DESC, id")
    return [document_record(row) for row in rows]


@router.get("/{doc_id}")
async def get_document(request: Request, doc_id: str):
    database = request.app.state.database
    document = await require_document(database, doc_id)
    async with database.connect() as connection:
        row = (await connection.execute_fetchall("SELECT COUNT(*) FROM pages WHERE doc_id = ?", (doc_id,)))[0]
    return {**document, "parsed_pages": row[0]}


@router.delete("/{doc_id}", status_code=204)
async def delete_document(request: Request, doc_id: str):
    database = request.app.state.database
    await require_document(database, doc_id)
    await request.app.state.job_runner.stop_document(doc_id)
    await request.app.state.document_parser.cancel(doc_id)
    async with database.connect() as connection:
        await connection.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
        await connection.commit()
    with suppress(FileNotFoundError):
        await asyncio.to_thread(shutil.rmtree, database.document_dir(doc_id))


@router.get("/{doc_id}/pages/{page_no}")
async def get_page(request: Request, doc_id: str, page_no: int):
    database = request.app.state.database
    document = await require_document(database, doc_id)
    if not 1 <= page_no <= document["page_count"]:
        raise HTTPException(404, "Page not found")
    async with database.connect() as connection:
        page = await (await connection.execute(
            "SELECT page_no, width, height, rotation FROM pages WHERE doc_id = ? AND page_no = ?", (doc_id, page_no)
        )).fetchone()
        if not page:
            raise HTTPException(409, "Page has not been parsed yet")
        blocks = await connection.execute_fetchall(
            "SELECT * FROM blocks WHERE doc_id = ? AND page_no = ? ORDER BY order_idx", (doc_id, page_no)
        )
    return {**dict(page), "blocks": [block_record(row) for row in blocks]}


@router.get("/{doc_id}/pdf")
async def get_pdf(request: Request, doc_id: str):
    database = request.app.state.database
    document = await require_document(database, doc_id)
    return FileResponse(
        database.document_dir(doc_id) / "source.pdf",
        media_type="application/pdf",
        filename=document["filename"],
        content_disposition_type="inline",
    )


@router.get("/{doc_id}/assets/{filename}")
async def get_asset(request: Request, doc_id: str, filename: str):
    database = request.app.state.database
    await require_document(database, doc_id)
    path = database.document_dir(doc_id) / "assets" / filename
    if path.suffix != ".png" or not path.is_file():
        raise HTTPException(404, "Asset not found")
    return FileResponse(path, media_type="image/png")


@router.get("/{doc_id}/outline")
async def get_outline(request: Request, doc_id: str, q: str = ""):
    database = request.app.state.database
    await require_document(database, doc_id)
    needle = q.strip().casefold()
    columns = "id, page_no, section_path, block_type, source_text, translated_md, status"
    async with database.connect() as connection:
        rows = await connection.execute_fetchall(
            f"""SELECT {columns} FROM blocks WHERE doc_id = ?
                AND ((? != '' AND block_type != 'header_footer')
                     OR block_type IN ('title', 'heading', 'figure', 'table', 'caption', 'display_math'))
                ORDER BY page_no, order_idx""",
            (doc_id, needle),
        )
    return [
        dict(row) for row in rows
        if not needle or any(needle in row[key].casefold() for key in ("source_text", "translated_md"))
    ]
