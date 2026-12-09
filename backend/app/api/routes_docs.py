import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from hashlib import sha256
from itertools import islice
import json
import logging
from pathlib import Path
import shutil
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel
import pymupdf

from ..config import MAX_PAGES
from ..db.database import Database
from ..db.models import block_record, block_row, document_record, utcnow
from ..parser.merger import merge_continuation
from ..parser.pdf_pipeline import SectionState, parse_pdf
from ..parser.vision_parser import enhance_page_with_vision, is_reference_only_page
from ..providers.codex_adapter import DEFAULT_CODEX_MODEL
from .routes_providers import build_provider, profile_record, require_profile, with_model_override

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/docs", tags=["documents"])
ParseMode = Literal["fast_native", "hybrid_ocr", "vision_vlm"]
VISION_KINDS = {"codex_app_server", "codex_exec", "openai_compat", "anthropic", "gemini"}


class VisionReparseRequest(BaseModel):
    provider_id: str | None = None
    model: str | None = None


def _is_codex_luna(profile: dict) -> bool:
    return profile["kind"] == "codex_app_server" and (
        profile["config"].get("model") or DEFAULT_CODEX_MODEL
    ) == DEFAULT_CODEX_MODEL


async def resolve_vision_provider(
    database: Database,
    requested_id: str | None = None,
    model_override: str | None = None,
):
    if requested_id:
        profile = await require_profile(database, requested_id, include_secrets=True)
        if profile["kind"] not in VISION_KINDS:
            raise HTTPException(400, "Selected provider does not support image/vision page parsing.")
        return build_provider(with_model_override(profile, model_override))
    async with database.connect() as connection:
        rows = await connection.execute_fetchall(
            "SELECT * FROM provider_profiles ORDER BY is_default DESC, created_at, id"
        )
    profiles = [profile_record(row, include_secrets=True) for row in rows]
    vision_profiles = [p for p in profiles if p["kind"] in VISION_KINDS]
    # The profile list puts the default first when multiple GPT-6 Luna profiles exist.
    for p in vision_profiles:
        if _is_codex_luna(p):
            return build_provider(with_model_override(p, model_override))
    if vision_profiles:
        return build_provider(with_model_override(vision_profiles[0], model_override))
    raise HTTPException(
        400,
        "Configure a vision-capable provider first (Codex App Server, Codex Exec, OpenAI, Anthropic, or Gemini).",
    )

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
            title = (metadata.get("title") or "").strip()
            toc = [
                {"level": level, "title": name, "page_no": page}
                for level, name, page in pdf.get_toc()
                if 1 <= page <= pdf.page_count
            ]
            return digest.hexdigest(), pdf.page_count, title, {
                "authors": metadata.get("author", "") or "",
                "toc": toc,
                "has_pdf_title": bool(title),
            }
    except (pymupdf.FileDataError, pymupdf.EmptyFileError, RuntimeError) as error:
        raise ValueError("Upload a readable, unencrypted PDF") from error


def _extract_first_title(pages: list[dict]) -> str:
    for page in pages[:2]:
        for block in page.get("blocks", []):
            if block.get("block_type") == "title":
                text = " ".join((block.get("source_text") or "").split()).strip()
                if len(text) >= 4:
                    return text[:300]
    return ""


def _page_has_visible_content(pdf_path: Path, page_no: int) -> bool:
    with pymupdf.open(pdf_path) as pdf:
        thumbnail = pdf[page_no - 1].get_pixmap(
            matrix=pymupdf.Matrix(0.25, 0.25), colorspace=pymupdf.csGRAY, alpha=False,
        )
        return min(thumbnail.samples, default=255) < 245


def _harmonize_vision_pages(pages: list[dict]) -> list[tuple[str, str | None, int, str]]:
    """Propagate SectionState and cross-page continuations after parallel Vision parsing."""
    updates: list[tuple[str, str | None, int, str]] = []
    state = SectionState()
    last_paragraph: dict | None = None
    for page in sorted(pages, key=lambda item: item["page_no"]):
        for block in page["blocks"]:
            kind = block["block_type"]
            old_sec = block.get("section_path") or ""
            old_grp = block.get("merge_group_id")
            old_part = int(block.get("merge_part") or 0)
            if kind == "heading":
                state.add_heading(block.get("source_text") or "")
                block["section_path"] = state.path
                last_paragraph = None
            elif kind == "title":
                block["section_path"] = ""
                last_paragraph = None
            else:
                if state.headings:
                    block["section_path"] = state.path
                if kind == "paragraph":
                    if (
                        last_paragraph is not None
                        and last_paragraph.get("page_no") != block.get("page_no")
                        and not block.get("merge_group_id")
                    ):
                        prev_grp = last_paragraph.get("merge_group_id")
                        prev_part = int(last_paragraph.get("merge_part") or 0)
                        merge_continuation(last_paragraph, block)
                        if (
                            last_paragraph.get("merge_group_id") != prev_grp
                            or int(last_paragraph.get("merge_part") or 0) != prev_part
                        ):
                            updates.append((
                                last_paragraph.get("section_path") or "",
                                last_paragraph.get("merge_group_id"),
                                int(last_paragraph.get("merge_part") or 0),
                                last_paragraph["id"],
                            ))
                    last_paragraph = block
                elif kind not in {"header_footer", "figure", "table", "caption", "footnote", "display_math"}:
                    last_paragraph = None
            if (
                (block.get("section_path") or "") != old_sec
                or block.get("merge_group_id") != old_grp
                or int(block.get("merge_part") or 0) != old_part
            ):
                updates.append((
                    block.get("section_path") or "",
                    block.get("merge_group_id"),
                    int(block.get("merge_part") or 0),
                    block["id"],
                ))
    return updates


class DocumentParser:
    def __init__(self, database: Database):
        self.database = database
        self.tasks: dict[str, asyncio.Task] = {}
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pdf-parser")
        self.parse_slot = asyncio.Lock()

    def start(self, doc_id: str, mode: ParseMode, vision_provider_id: str | None = None, vision_model: str | None = None):
        if doc_id in self.tasks:
            return
        self.tasks[doc_id] = asyncio.create_task(self.run(doc_id, mode, vision_provider_id, vision_model))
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
                "SELECT id, parse_mode, meta_json FROM documents WHERE status IN ('uploaded', 'parsing')"
            )
        for row in rows:
            meta = json.loads(row["meta_json"]) if row["meta_json"] else {}
            self.start(row["id"], row["parse_mode"], meta.get("vision_provider_id"), meta.get("vision_model"))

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
        await asyncio.to_thread(self.executor.shutdown, wait=True, cancel_futures=True)

    async def run(self, doc_id: str, mode: ParseMode, vision_provider_id: str | None = None, vision_model: str | None = None):
        async with self.parse_slot:
            try:
                await self.parse(doc_id, mode, vision_provider_id, vision_model)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                logger.warning("Document %s parse failed: %s", doc_id, error)

                async def _mark_failed(connection):
                    row = await (await connection.execute(
                        "SELECT meta_json FROM documents WHERE id = ?", (doc_id,)
                    )).fetchone()
                    if row:
                        meta = json.loads(row["meta_json"] or "{}")
                        meta["parse_error"] = str(error)
                        await connection.execute(
                            "UPDATE documents SET status = 'parse_failed', meta_json = ?, updated_at = ? WHERE id = ?",
                            (json.dumps(meta, ensure_ascii=False), utcnow(), doc_id),
                        )

                with suppress(Exception):
                    await self.database.run_write(_mark_failed)

    async def _insert_pages(self, doc_id: str, batch: list[dict]):
        now = utcnow()

        async def _write(connection):
            await connection.executemany(
                "INSERT INTO pages (doc_id, page_no, width, height, rotation) VALUES (?, ?, ?, ?, ?)",
                [(doc_id, p["page_no"], p["width"], p["height"], p.get("rotation", 0)) for p in batch],
            )
            await connection.executemany(
                INSERT_BLOCK, [block_row(block, doc_id, now) for page in batch for block in page["blocks"]]
            )

        await self.database.run_write(_write)

    async def parse(self, doc_id: str, mode: ParseMode, vision_provider_id: str | None = None, vision_model: str | None = None):
        directory = self.database.document_dir(doc_id)
        assets = directory / "assets"
        assets.mkdir(exist_ok=True)
        source_pdf = directory / "source.pdf"

        vision_provider = None
        if mode == "vision_vlm":
            try:
                if vision_model and vision_model.strip():
                    vision_provider = await resolve_vision_provider(self.database, vision_provider_id, model_override=vision_model)
                else:
                    vision_provider = await resolve_vision_provider(self.database, vision_provider_id)
            except HTTPException as exc:
                raise RuntimeError(exc.detail) from exc

        async def _mark_parsing(connection):
            await connection.execute("DELETE FROM blocks WHERE doc_id = ?", (doc_id,))
            await connection.execute("DELETE FROM pages WHERE doc_id = ?", (doc_id,))
            await connection.execute(
                "UPDATE documents SET status = 'parsing', updated_at = ? WHERE id = ?", (utcnow(), doc_id)
            )

        await self.database.run_write(_mark_parsing)

        detected_title = ""
        vision_warnings: list[dict] = []

        if vision_provider is not None:
            try:
                native_pages = await self.run_pdf(lambda: list(parse_pdf(source_pdf, assets, "fast_native")))
                concurrency = max(1, min(6, int(getattr(vision_provider, "concurrency_limit", 2) or 2)))
                semaphore = asyncio.Semaphore(concurrency)
                attempted = 0
                succeeded = 0

                async def _process_page(page: dict):
                    nonlocal attempted, succeeded
                    has_content = any(b["block_type"] != "header_footer" for b in page["blocks"])
                    if not page["blocks"]:
                        has_content = await self.run_pdf(_page_has_visible_content, source_pdf, page["page_no"])
                    if has_content and not is_reference_only_page(page):
                        attempted += 1
                        async with semaphore:
                            try:
                                page["blocks"] = await enhance_page_with_vision(
                                    source_pdf,
                                    page["page_no"],
                                    page,
                                    vision_provider,
                                    render_fn=self.run_pdf,
                                )
                                succeeded += 1
                            except asyncio.CancelledError:
                                raise
                            except Exception as exc:
                                logger.warning(
                                    "Vision parse failed on doc %s page %d, using native fallback: %s",
                                    doc_id, page["page_no"], exc,
                                )
                                vision_warnings.append({"page_no": page["page_no"], "error": str(exc)[:240]})
                    await self._insert_pages(doc_id, [page])

                tasks = [asyncio.create_task(_process_page(page)) for page in native_pages]
                try:
                    await asyncio.gather(*tasks)
                except BaseException:
                    for task in tasks:
                        if not task.done():
                            task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                    raise

                if attempted > 0 and succeeded == 0:
                    first_err = vision_warnings[0]["error"] if vision_warnings else "Unknown vision error"
                    raise RuntimeError(f"Vision parsing failed on all pages: {first_err}")

                harmonized = _harmonize_vision_pages(native_pages)
                if harmonized:
                    async def _apply_harmonized(connection):
                        await connection.executemany(
                            "UPDATE blocks SET section_path = ?, merge_group_id = ?, merge_part = ? WHERE id = ?",
                            harmonized,
                        )

                    await self.database.run_write(_apply_harmonized)
                detected_title = _extract_first_title(native_pages)
            finally:
                with suppress(Exception):
                    await vision_provider.aclose()
        else:
            pages = iter(parse_pdf(source_pdf, assets, mode))
            loop = asyncio.get_running_loop()
            first_pages: list[dict] = []
            try:
                while batch := await loop.run_in_executor(self.executor, lambda: list(islice(pages, 10))):
                    if len(first_pages) < 2:
                        first_pages.extend(batch[: 2 - len(first_pages)])
                    await self._insert_pages(doc_id, batch)
            finally:
                if close := getattr(pages, "close", None):
                    await loop.run_in_executor(self.executor, close)
            detected_title = _extract_first_title(first_pages)

        async def _mark_parsed(connection):
            row = await (await connection.execute(
                "SELECT title, meta_json FROM documents WHERE id = ?", (doc_id,)
            )).fetchone()
            if not row:
                return
            meta = json.loads(row["meta_json"] or "{}")
            meta.pop("parse_error", None)
            if vision_warnings:
                meta["vision_warnings"] = sorted(vision_warnings, key=lambda item: item["page_no"])
            else:
                meta.pop("vision_warnings", None)
            new_title = row["title"]
            if detected_title and not meta.get("has_pdf_title"):
                new_title = detected_title
            await connection.execute(
                "UPDATE documents SET status = 'parsed', title = ?, meta_json = ?, updated_at = ? WHERE id = ?",
                (new_title, json.dumps(meta, ensure_ascii=False), utcnow(), doc_id),
            )

        await self.database.run_write(_mark_parsed)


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
    parse_mode: Annotated[ParseMode | None, Form()] = None,
    vision_provider_id: Annotated[str | None, Form()] = None,
    vision_model: Annotated[str | None, Form()] = None,
):
    database = request.app.state.database
    if parse_mode is None:
        async with database.connect() as connection:
            default = await (await connection.execute(
                "SELECT * FROM provider_profiles WHERE is_default = 1 ORDER BY created_at, id LIMIT 1"
            )).fetchone()
        use_vision = bool(vision_provider_id or vision_model or (default and _is_codex_luna(profile_record(default))))
        parse_mode = "vision_vlm" if use_vision else "fast_native"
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
        if vision_provider_id:
            meta["vision_provider_id"] = vision_provider_id
        if vision_model and vision_model.strip():
            meta["vision_model"] = vision_model.strip()

        async def persist_and_start():
            nonlocal stored
            now = utcnow()

            async def _insert(connection):
                await connection.execute(
                    """INSERT INTO documents (id, title, filename, file_hash, page_count, source_lang,
                       target_lang, parse_mode, meta_json, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (doc_id, title or Path(filename).stem, filename, fingerprint, count,
                     source_lang, target_lang, parse_mode, json.dumps(meta, ensure_ascii=False), now, now),
                )

            await database.run_write(_insert)
            stored = True
            request.app.state.document_parser.start(doc_id, parse_mode, vision_provider_id, vision_model)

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
        rows = await connection.execute_fetchall(
            """SELECT d.*,
                      COALESCE(s.translatable_blocks, 0) AS translatable_blocks,
                      COALESCE(s.translated_blocks, 0) AS translated_blocks,
                      COALESCE(s.failed_blocks, 0) AS failed_blocks
               FROM documents d
               LEFT JOIN (
                   SELECT doc_id,
                          SUM(CASE WHEN block_type IN ('title','heading','paragraph','caption','footnote','table')
                                        AND TRIM(source_md) != '' AND status != 'skipped' THEN 1 ELSE 0 END) AS translatable_blocks,
                          SUM(CASE WHEN block_type IN ('title','heading','paragraph','caption','footnote','table')
                                        AND TRIM(source_md) != '' AND status IN ('translated','edited') THEN 1 ELSE 0 END) AS translated_blocks,
                          SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed_blocks
                   FROM blocks
                   GROUP BY doc_id
               ) s ON s.doc_id = d.id
               ORDER BY d.created_at DESC, d.id"""
        )
    return [document_record(row) for row in rows]


@router.get("/{doc_id}")
async def get_document(request: Request, doc_id: str):
    database = request.app.state.database
    document = await require_document(database, doc_id)
    async with database.connect() as connection:
        page_row = (await connection.execute_fetchall("SELECT COUNT(*) FROM pages WHERE doc_id = ?", (doc_id,)))[0]
        stat_row = (await connection.execute_fetchall(
            """SELECT
                   COALESCE(SUM(CASE WHEN block_type IN ('title','heading','paragraph','caption','footnote','table')
                                          AND TRIM(source_md) != '' AND status != 'skipped' THEN 1 ELSE 0 END), 0) AS translatable_blocks,
                   COALESCE(SUM(CASE WHEN block_type IN ('title','heading','paragraph','caption','footnote','table')
                                          AND TRIM(source_md) != '' AND status IN ('translated','edited') THEN 1 ELSE 0 END), 0) AS translated_blocks,
                   COALESCE(SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END), 0) AS failed_blocks
               FROM blocks WHERE doc_id = ?""",
            (doc_id,),
        ))[0]
    return {
        **document,
        "parsed_pages": page_row[0],
        "translatable_blocks": stat_row["translatable_blocks"],
        "translated_blocks": stat_row["translated_blocks"],
        "failed_blocks": stat_row["failed_blocks"],
    }


@router.delete("/{doc_id}", status_code=204)
async def delete_document(request: Request, doc_id: str):
    database = request.app.state.database
    await require_document(database, doc_id)
    await request.app.state.job_runner.stop_document(doc_id)
    await request.app.state.document_parser.cancel(doc_id)

    async def _delete(connection):
        await connection.execute("DELETE FROM documents WHERE id = ?", (doc_id,))

    await database.run_write(_delete)
    await asyncio.to_thread(shutil.rmtree, database.document_dir(doc_id), True)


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
    pdf_path = database.document_dir(doc_id) / "source.pdf"
    if not pdf_path.is_file():
        raise HTTPException(404, "Original PDF file is missing")
    return FileResponse(
        pdf_path,
        media_type="application/pdf",
        filename=document["filename"],
        content_disposition_type="inline",
    )


@router.get("/{doc_id}/assets/{filename}")
async def get_asset(request: Request, doc_id: str, filename: str):
    database = request.app.state.database
    await require_document(database, doc_id)
    assets_root = (database.document_dir(doc_id) / "assets").resolve()
    path = (assets_root / filename).resolve()
    if not path.is_relative_to(assets_root) or path.suffix.lower() != ".png" or not path.is_file():
        raise HTTPException(404, "Asset not found")
    return FileResponse(path, media_type="image/png")


@router.get("/{doc_id}/outline")
async def get_outline(request: Request, doc_id: str, q: str = "", status: str = ""):
    database = request.app.state.database
    await require_document(database, doc_id)
    needle = q.strip().casefold()
    status_filter = status.strip().lower()
    columns = "id, page_no, section_path, block_type, source_text, translated_md, status, caption_of"
    include_all_blocks = bool(needle or (status_filter and status_filter != "all"))
    async with database.connect() as connection:
        rows = await connection.execute_fetchall(
            f"""SELECT {columns} FROM blocks WHERE doc_id = ?
                AND ((? = 1 AND block_type != 'header_footer')
                     OR block_type IN ('title', 'heading', 'figure', 'table', 'caption', 'display_math'))
                ORDER BY page_no, order_idx""",
            (doc_id, 1 if include_all_blocks else 0),
        )
    caption_map: dict[str, tuple[str, str]] = {}
    for row in rows:
        target_id = row["caption_of"]
        if row["block_type"] == "caption" and target_id and target_id not in caption_map:
            caption_map[target_id] = (row["source_text"] or "", row["translated_md"] or "")

    items = []
    for row in rows:
        item = dict(row)
        item.pop("caption_of", None)
        if item["block_type"] in {"figure", "table"} and not item["source_text"].strip():
            bound = caption_map.get(item["id"])
            if bound:
                item["source_text"] = bound[0]
                if not item["translated_md"].strip() and bound[1]:
                    item["translated_md"] = bound[1]
        if status_filter and status_filter != "all" and item["status"] != status_filter:
            continue
        if needle and not any(needle in (item[key] or "").casefold() for key in ("source_text", "translated_md")):
            continue
        items.append(item)
    return items


@router.post("/{doc_id}/pages/{page_no}/vision-reparse")
async def vision_reparse_page(request: Request, doc_id: str, page_no: int, body: VisionReparseRequest | None = None):
    database = request.app.state.database
    document = await require_document(database, doc_id)
    if document["status"] != "parsed":
        raise HTTPException(409, "Wait for the paper to finish parsing")
    if not 1 <= page_no <= document["page_count"]:
        raise HTTPException(404, "Page not found")
    source_pdf = database.document_dir(doc_id) / "source.pdf"
    if not source_pdf.is_file():
        raise HTTPException(404, "Original PDF file is missing")

    async with database.connect() as connection:
        active = await (await connection.execute(
            "SELECT 1 FROM translation_jobs WHERE doc_id = ? AND status IN ('queued', 'running', 'paused') LIMIT 1",
            (doc_id,),
        )).fetchone()
        if active is not None:
            raise HTTPException(409, "Cancel or finish the active/paused translation job before reparsing a page.")
        page_row = await (await connection.execute(
            "SELECT page_no, width, height, rotation FROM pages WHERE doc_id = ? AND page_no = ?",
            (doc_id, page_no),
        )).fetchone()
        if page_row is None:
            raise HTTPException(409, "Page metadata is not ready yet")
        existing_rows = await connection.execute_fetchall(
            "SELECT * FROM blocks WHERE doc_id = ? AND page_no = ? ORDER BY order_idx",
            (doc_id, page_no),
        )
        prev_sec_row = await (await connection.execute(
            """SELECT section_path FROM blocks WHERE doc_id = ? AND page_no < ? AND section_path != ''
               ORDER BY page_no DESC, order_idx DESC LIMIT 1""",
            (doc_id, page_no),
        )).fetchone()

    req_pid = body.provider_id if body else None
    req_model = (body.model or "").strip() if body else ""
    provider = (
        await resolve_vision_provider(database, req_pid, model_override=req_model)
        if req_model else await resolve_vision_provider(database, req_pid)
    )
    native_blocks = [block_record(row) for row in existing_rows]
    native_page = {**dict(page_row), "blocks": native_blocks}
    state = SectionState()
    prev_sec = prev_sec_row["section_path"] if prev_sec_row else ""
    state.seed_path(prev_sec)
    try:
        updated_blocks = await enhance_page_with_vision(
            source_pdf,
            page_no,
            native_page,
            provider,
            render_fn=request.app.state.document_parser.run_pdf,
            state=state,
        )
    except Exception as error:
        raise HTTPException(422, f"Vision page parsing failed: {error}") from error
    finally:
        with suppress(Exception):
            await provider.aclose()

    now = utcnow()

    async def _commit_reparse(connection):
        still_exists = await (await connection.execute(
            "SELECT 1 FROM documents WHERE id = ?", (doc_id,)
        )).fetchone()
        if still_exists is None:
            raise HTTPException(404, "Document not found")
        busy = await (await connection.execute(
            "SELECT 1 FROM translation_jobs WHERE doc_id = ? AND status IN ('queued', 'running', 'paused') LIMIT 1",
            (doc_id,),
        )).fetchone()
        if busy is not None:
            raise HTTPException(409, "Cancel or finish the active/paused translation job before reparsing a page.")
        await connection.execute("DELETE FROM blocks WHERE doc_id = ? AND page_no = ?", (doc_id, page_no))
        await connection.executemany(INSERT_BLOCK, [block_row(block, doc_id, now) for block in updated_blocks])
        await connection.execute("UPDATE documents SET updated_at = ? WHERE id = ?", (now, doc_id))
        return await connection.execute_fetchall(
            "SELECT * FROM blocks WHERE doc_id = ? AND page_no = ? ORDER BY order_idx",
            (doc_id, page_no),
        )

    refreshed = await database.run_write(_commit_reparse)
    return {**dict(page_row), "blocks": [block_record(row) for row in refreshed]}
