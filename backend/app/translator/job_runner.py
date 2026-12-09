import asyncio
from collections.abc import AsyncIterator
from contextlib import suppress
import logging
from pathlib import Path
import sqlite3
from uuid import uuid4

from ..db.models import document_record, utcnow
from ..providers.base import FatalProviderError
from .batcher import (
    API_KINDS, _make_unit, batch_units, cache_key, context_for, create_units,
    preceding_context, split_translation,
)
from .glossary import ANALYSIS_SCHEMA, analysis_prompt, extract_analysis, load_glossary, save_analysis
from .validator import TranslationValidationError, validate_batch

logger = logging.getLogger(__name__)

ACTIVE = {"queued", "running", "paused"}
TERMINAL = {"completed", "failed", "cancelled"}
TRANSLATABLE = {"title", "heading", "paragraph", "caption", "footnote", "table", "reference"}
MAX_RETRIES = 2
BATCH_TIMEOUT = 90.0
_STREAM_CLOSE = object()

READ_JOB = """
SELECT jobs.*, options.pre_analyze, options.block_id, options.instruction, options.model_override
FROM translation_jobs jobs
JOIN translation_job_options options ON options.job_id = jobs.id
WHERE jobs.id = ?
"""


class JobError(ValueError):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


async def _read_job(connection, job_id):
    row = await (await connection.execute(READ_JOB, (job_id,))).fetchone()
    return dict(row) if row else None


async def _await_commit(operation):
    task = asyncio.create_task(operation)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.gather(task, return_exceptions=True)
        raise


class JobRunner:
    def __init__(self, database, resolve_provider):
        self.database = database
        self.resolve_provider = resolve_provider
        self._tasks = {}
        self._listeners = {}
        self._slots = {}
        self._analysis_locks: dict[str, asyncio.Lock] = {}
        self._gate = asyncio.Lock()
        self._closing = False

    async def startup(self):
        async def _init(connection):
            await connection.executescript(Path(__file__).with_name("job_schema.sql").read_text())
            with suppress(sqlite3.OperationalError):
                await connection.execute("ALTER TABLE translation_job_options ADD COLUMN model_override TEXT")
            await connection.execute(
                "UPDATE translation_jobs SET status = 'queued', updated_at = ? WHERE status = 'running'",
                (utcnow(),),
            )
            queued = await connection.execute_fetchall(
                """SELECT j.id FROM translation_jobs j JOIN translation_job_options o ON o.job_id = j.id
                   WHERE j.status = 'queued' ORDER BY j.created_at"""
            )
            await connection.commit()
            return queued

        queued = await self.database.run_write(_init)
        for row in queued:
            self._start(row["id"])

    async def close(self):
        self._closing = True
        # Wake and close all active SSE listeners so uvicorn shuts down cleanly.
        for listeners in list(self._listeners.values()):
            for queue in list(listeners):
                if queue.full():
                    with suppress(asyncio.QueueEmpty):
                        queue.get_nowait()
                with suppress(asyncio.QueueFull):
                    queue.put_nowait((_STREAM_CLOSE, {}))
        async with self._gate:
            tasks = list(self._tasks.values())
            for task in tasks:
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def get_job(self, job_id):
        async with self.database.connect() as connection:
            return await _read_job(connection, job_id)

    async def _document(self, doc_id):
        async with self.database.connect() as connection:
            row = await (await connection.execute("SELECT * FROM documents WHERE id = ?", (doc_id,))).fetchone()
        if row is None:
            raise JobError(404, "Document not found")
        return document_record(row)

    async def create_job(
        self, doc_id, page_start, page_end, provider_id, style_preset, skip_references,
        pre_analyze=True, block_id=None, instruction="", model_override=None,
    ):
        async with self._gate:
            if self._closing:
                raise JobError(503, "Translation worker is shutting down")

            async def _create(connection):
                await connection.execute("BEGIN IMMEDIATE")
                doc = await (await connection.execute(
                    "SELECT status, page_count FROM documents WHERE id = ?", (doc_id,),
                )).fetchone()
                if not doc:
                    raise JobError(404, "Document not found")
                if doc["status"] != "parsed":
                    raise JobError(409, "Wait for the paper to finish parsing")
                if not 1 <= page_start <= page_end <= doc["page_count"]:
                    raise JobError(400, "Page range is outside the selected paper")
                rows = await connection.execute_fetchall(
                    """SELECT id, status, block_type, updated_at, source_md FROM blocks
                       WHERE doc_id = ? AND page_no BETWEEN ? AND ? AND (? IS NULL OR id = ?)
                       ORDER BY page_no, order_idx""",
                    (doc_id, page_start, page_end, block_id, block_id),
                )
                candidates = [
                    row for row in rows
                    if row["block_type"] in TRANSLATABLE and row["source_md"].strip()
                    and (block_id or not skip_references or row["block_type"] != "reference")
                    and (block_id or row["status"] != "skipped" or row["block_type"] == "reference")
                ]
                if block_id and not candidates:
                    raise JobError(400, "This block has no translatable text")
                members = [
                    (
                        row["id"],
                        row["updated_at"],
                        "done" if not block_id and row["status"] in {"translated", "edited"} else "pending",
                    )
                    for row in candidates
                ]
                pending = [member[0] for member in members if member[2] == "pending"]
                await self._ensure_available(connection, doc_id, pending)

                job_id = uuid4().hex
                now = utcnow()
                await connection.execute(
                    """INSERT INTO translation_jobs
                       (id, doc_id, page_start, page_end, provider_id, style_preset, skip_references, status,
                        total_blocks, completed_blocks, current_page, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        job_id, doc_id, page_start, page_end, provider_id, style_preset, int(skip_references),
                        "queued" if pending else "completed",
                        len(members), len(members) - len(pending), page_start, now, now,
                    ),
                )
                clean_model = (model_override or "").strip() or None
                await connection.execute(
                    """INSERT INTO translation_job_options(job_id, pre_analyze, block_id, instruction, model_override)
                       VALUES (?, ?, ?, ?, ?)""",
                    (job_id, int(pre_analyze), block_id, instruction, clean_model),
                )
                await connection.executemany(
                    """INSERT INTO translation_job_blocks(job_id, block_id, baseline_updated_at, status)
                       VALUES (?, ?, ?, ?)""",
                    [(job_id, *member) for member in members],
                )
                snapshot = await _read_job(connection, job_id)
                await connection.commit()
                return job_id, pending, snapshot

            job_id, pending, snapshot = await _await_commit(self.database.run_write(_create))
            if pending:
                self._start(job_id)
        return snapshot

    @staticmethod
    async def _ensure_available(connection, doc_id, pending, except_job=None):
        if not pending:
            return
        busy = await connection.execute_fetchall(
            """SELECT b.block_id FROM translation_job_blocks b
               JOIN translation_jobs j ON j.id = b.job_id
               WHERE j.doc_id = ? AND j.status IN ('queued', 'running', 'paused')
                 AND b.status = 'pending' AND (? IS NULL OR j.id != ?)""",
            (doc_id, except_job, except_job),
        )
        if set(pending).intersection(row["block_id"] for row in busy):
            raise JobError(409, "Some selected blocks already belong to an active translation job")

    async def control(self, job_id, action):
        action = action.replace("_", "-")
        start = stop = False
        prev_status = None
        next_status = None

        async with self._gate:
            async def _update(connection):
                nonlocal start, stop, prev_status, next_status
                await connection.execute("BEGIN IMMEDIATE")
                job = await _read_job(connection, job_id)
                if job is None:
                    raise JobError(404, "Translation job not found")
                status = prev_status = job["status"]
                next_status = status
                if action == "pause" and status in ACTIVE:
                    next_status, stop = "paused", status != "paused"
                elif action == "resume" and status in ACTIVE:
                    if status == "paused":
                        next_status, start = "queued", True
                elif action == "cancel" and status in ACTIVE | {"cancelled"}:
                    next_status, stop = "cancelled", status != "cancelled"
                    await connection.execute(
                        "UPDATE translation_job_blocks SET status = 'cancelled' WHERE job_id = ? AND status = 'pending'",
                        (job_id,),
                    )
                elif action == "retry-failed" and status in TERMINAL:
                    failed = await connection.execute_fetchall(
                        "SELECT block_id FROM translation_job_blocks WHERE job_id = ? AND status = 'failed'", (job_id,),
                    )
                    if not failed:
                        raise JobError(409, "This job has no failed blocks to retry")
                    await self._ensure_available(connection, job["doc_id"], [row["block_id"] for row in failed], job_id)
                    # Refresh baseline_updated_at from current blocks.updated_at so retries never hit stale locks.
                    await connection.execute(
                        """UPDATE translation_job_blocks
                           SET status = 'pending',
                               error_msg = NULL,
                               baseline_updated_at = COALESCE(
                                   (SELECT updated_at FROM blocks WHERE blocks.id = translation_job_blocks.block_id),
                                   baseline_updated_at
                               )
                           WHERE job_id = ? AND status = 'failed'""",
                        (job_id,),
                    )
                    next_status, start = "queued", True
                elif action in {"pause", "resume", "cancel", "retry-failed"}:
                    raise JobError(409, f"Cannot {action} a {status} job")
                else:
                    raise JobError(400, "Unknown translation job action")
                await connection.execute(
                    """UPDATE translation_jobs SET status = ?, updated_at = ?,
                       failed_blocks = (SELECT COUNT(*) FROM translation_job_blocks WHERE job_id = ? AND status = 'failed'),
                       error_msg = CASE WHEN ? THEN NULL ELSE error_msg END WHERE id = ?""",
                    (next_status, utcnow(), job_id, int(start), job_id),
                )
                snapshot = await _read_job(connection, job_id)
                await connection.commit()
                return snapshot

            snapshot = await _await_commit(self.database.run_write(_update))
            task_to_stop = self._tasks.get(job_id) if stop else None
            prev_task = self._tasks.get(job_id) if (start and prev_status in TERMINAL) else None

        # Await task cancellation outside _gate so slow provider teardown never blocks other jobs.
        if task_to_stop is not None:
            task_to_stop.cancel()
            await asyncio.gather(task_to_stop, return_exceptions=True)
        if prev_task is not None:
            await asyncio.gather(prev_task, return_exceptions=True)
        if start:
            async with self._gate:
                self._start(job_id)
        self._publish(job_id, "job_done" if next_status in TERMINAL else "progress", snapshot)
        return snapshot

    async def stop_document(self, doc_id):
        async with self._gate:
            async def _cancel_doc(connection):
                await connection.execute("BEGIN IMMEDIATE")
                rows = await connection.execute_fetchall(
                    "SELECT id FROM translation_jobs WHERE doc_id = ? AND status IN ('queued', 'running', 'paused')",
                    (doc_id,),
                )
                await connection.execute(
                    """UPDATE translation_jobs SET status = 'cancelled', updated_at = ?
                       WHERE doc_id = ? AND status IN ('queued', 'running', 'paused')""",
                    (utcnow(), doc_id),
                )
                await connection.executemany(
                    "UPDATE translation_job_blocks SET status = 'cancelled' WHERE job_id = ? AND status = 'pending'",
                    [(row["id"],) for row in rows],
                )
                await connection.commit()
                return [row["id"] for row in rows]

            job_ids = await self.database.run_write(_cancel_doc)
            tasks = [self._tasks[jid] for jid in job_ids if jid in self._tasks]

        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for job_id in job_ids:
            if job := await self.get_job(job_id):
                self._publish(job_id, "job_done", job)

    async def events(self, job_id) -> AsyncIterator[tuple[str, dict]]:
        queue = asyncio.Queue(maxsize=256)
        listeners = self._listeners.setdefault(job_id, set())
        listeners.add(queue)
        try:
            job = await self.get_job(job_id)
            if job is None:
                raise JobError(404, "Translation job not found")
            # Drop any pre-snapshot queued progress events to prevent out-of-order jumps.
            while not queue.empty():
                with suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
            initial = {"job_id": job_id, **job}
            if job["status"] in TERMINAL:
                yield "job_done", initial
                return
            yield "progress", initial
            while True:
                if self._closing:
                    return
                try:
                    async with asyncio.timeout(15):
                        event, payload = await queue.get()
                except TimeoutError:
                    yield "heartbeat", {"job_id": job_id}
                    continue
                if event is _STREAM_CLOSE:
                    return
                yield event, payload
                if event == "job_done":
                    return
        finally:
            listeners.discard(queue)
            if not listeners:
                self._listeners.pop(job_id, None)

    def _publish(self, job_id, event, payload):
        for queue in list(self._listeners.get(job_id, ())):
            if queue.full():
                with suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
            with suppress(asyncio.QueueFull):
                queue.put_nowait((event, {"job_id": job_id, **payload}))

    def _start(self, job_id):
        if self._closing:
            return
        if old := self._tasks.get(job_id):
            if not old.done():
                return
        task = asyncio.create_task(self._run(job_id), name=f"translate:{job_id}")
        self._tasks[job_id] = task

        def clear(finished):
            if self._tasks.get(job_id) is finished:
                self._tasks.pop(job_id, None)

        task.add_done_callback(clear)

    @staticmethod
    def _concurrency(provider):
        if provider.kind in API_KINDS:
            cap = 16
        elif provider.kind == "codex_app_server":
            cap = 6
        elif provider.kind == "codex_exec":
            cap = 4
        else:
            cap = 2
        return max(1, min(cap, getattr(provider, "concurrency_limit", 1) or 1))

    @staticmethod
    def _timeout_for(provider) -> float:
        configured = getattr(provider, "timeout", BATCH_TIMEOUT)
        try:
            return max(BATCH_TIMEOUT, float(configured))
        except (TypeError, ValueError):
            return BATCH_TIMEOUT

    def _slot(self, provider_id):
        return self._slots[provider_id][1]

    def _acquire_provider(self, provider_id, provider):
        count, semaphore = self._slots.get(provider_id, (0, None))
        if semaphore is None:
            semaphore = asyncio.Semaphore(self._concurrency(provider))
        self._slots[provider_id] = (count + 1, semaphore)

    def _release_provider(self, provider_id):
        if provider_id not in self._slots:
            return
        count, semaphore = self._slots[provider_id]
        if count <= 1:
            self._slots.pop(provider_id, None)
        else:
            self._slots[provider_id] = (count - 1, semaphore)

    async def _full_content(self, doc_id):
        async with self.database.connect() as connection:
            rows = await connection.execute_fetchall(
                """SELECT id, page_no, block_type, source_text FROM blocks WHERE doc_id = ?
                   ORDER BY page_no, order_idx""",
                (doc_id,),
            )
        return [dict(row) for row in rows]

    async def _analysis(self, document, provider_id, provider, blocks):
        timeout = self._timeout_for(provider)
        async with self._slot(provider_id), asyncio.timeout(timeout):
            raw = await provider.generate(analysis_prompt(document, blocks), ANALYSIS_SCHEMA, section="Pre-analysis")
        brief, terms = extract_analysis(raw)
        count = await save_analysis(self.database, document["id"], brief, terms)
        return {"paper_brief": brief, "added_terms": count}

    async def extract_glossary(self, doc_id, provider_id):
        document = await self._document(doc_id)
        if document["status"] != "parsed":
            raise JobError(409, "Wait for the paper to finish parsing")
        provider = await self.resolve_provider(provider_id)
        self._acquire_provider(provider_id, provider)
        try:
            return await self._analysis(document, provider_id, provider, await self._full_content(doc_id))
        finally:
            self._release_provider(provider_id)
            with suppress(Exception):
                await provider.aclose()

    async def _start_running(self, job_id):
        async def _mark(connection):
            cursor = await connection.execute(
                "UPDATE translation_jobs SET status = 'running', updated_at = ? WHERE id = ? AND status = 'queued'",
                (utcnow(), job_id),
            )
            snapshot = await _read_job(connection, job_id) if cursor.rowcount else None
            await connection.commit()
            return snapshot

        return await self.database.run_write(_mark)

    async def _pending(self, job_id):
        async with self.database.connect() as connection:
            rows = await connection.execute_fetchall(
                """SELECT blocks.*, members.baseline_updated_at
                   FROM translation_job_blocks members JOIN blocks ON members.block_id = blocks.id
                   WHERE members.job_id = ? AND members.status = 'pending'
                   ORDER BY blocks.page_no, blocks.order_idx""",
                (job_id,),
            )
        return [dict(row) for row in rows]

    async def _run(self, job_id):
        provider = None
        acquired_provider_id = None
        job = None
        error = None
        cancelled = False
        try:
            job = await self._start_running(job_id)
            if job is None:
                return
            self._publish(job_id, "progress", job)
            document = await self._document(job["doc_id"])
            model_override = (job.get("model_override") or "").strip()
            provider = (
                await self.resolve_provider(job["provider_id"], model_override)
                if model_override else await self.resolve_provider(job["provider_id"])
            )
            self._acquire_provider(job["provider_id"], provider)
            acquired_provider_id = job["provider_id"]
            blocks = await self._full_content(job["doc_id"])
            if job["pre_analyze"] and not document["meta"].get("paper_brief"):
                lock = self._analysis_locks.setdefault(job["doc_id"], asyncio.Lock())
                async with lock:
                    refreshed = await self._document(job["doc_id"])
                    if refreshed["meta"].get("paper_brief"):
                        document["meta"]["paper_brief"] = refreshed["meta"]["paper_brief"]
                    else:
                        try:
                            analysis = await self._analysis(document, job["provider_id"], provider, blocks)
                            document["meta"]["paper_brief"] = analysis["paper_brief"]
                        except FatalProviderError:
                            raise
                        except Exception as exc:
                            logger.warning("Pre-analysis failed for doc %s: %s", job["doc_id"], exc)
            glossary = await load_glossary(self.database, job["doc_id"])
            pending = await self._pending(job_id)
            units = list(create_units(pending, preceding_context(blocks)))
            batches = list(batch_units(units, provider.kind))
            await self._run_batches(batches, job, document, glossary, provider)
        except asyncio.CancelledError:
            cancelled = True
            raise
        except Exception as exc:
            error = str(exc) or type(exc).__name__
        finally:
            if acquired_provider_id is not None:
                self._release_provider(acquired_provider_id)
            if provider is not None:
                with suppress(Exception):
                    await provider.aclose()
            if job is not None and not cancelled:
                try:
                    await self._finish(job_id, error)
                except Exception as finish_exc:
                    logger.exception("Failed to finalize job %s: %s", job_id, finish_exc)

    async def _run_batches(self, batches, job, document, glossary, provider):
        """Run batches via a sliding worker pool so one slow batch never stalls other workers."""
        if not batches:
            return
        concurrency = self._concurrency(provider)
        fatal_error: list[BaseException] = []
        queue: asyncio.Queue = asyncio.Queue()
        for batch in batches:
            queue.put_nowait(batch)

        async def worker():
            while not fatal_error:
                try:
                    batch = queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                try:
                    await self._translate(batch, job, document, glossary, provider)
                except FatalProviderError as exc:
                    if not fatal_error:
                        fatal_error.append(exc)
                    return

        workers = [asyncio.create_task(worker()) for _ in range(min(concurrency, len(batches)))]
        try:
            await asyncio.gather(*workers)
        except BaseException:
            for w in workers:
                w.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            raise
        if fatal_error:
            raise fatal_error[0]

    async def _cached(self, key):
        async with self.database.connect() as connection:
            return await (await connection.execute(
                "SELECT translated_md, provider_id FROM translation_memory WHERE cache_key = ?",
                (key,),
            )).fetchone()

    async def _translate(self, batch, job, document, glossary, provider, attempt=0, feedback=""):
        context = context_for(document, job, batch, glossary)
        cache_provider = f"{job['provider_id']}:{job['model_override']}" if job.get("model_override") else job["provider_id"]
        remaining = []
        for unit in batch:
            key = cache_key(unit, context, cache_provider)
            cached = None if job["block_id"] else await self._cached(key)
            if cached:
                try:
                    parts = split_translation(unit, cached["translated_md"])
                except TranslationValidationError:
                    pass
                else:
                    await self._checkpoint(job, unit, parts, provider_id=cached["provider_id"])
                    continue
            remaining.append(unit)
        if not remaining:
            return
        context = context_for(document, job, remaining, glossary)
        request_context = context
        if feedback:
            request_context = context.model_copy(update={
                "instruction": f"{context.instruction}\nCorrect the previous response. {feedback}".strip(),
            })
        timeout = self._timeout_for(provider)
        try:
            items = [unit.item for unit in remaining]
            async with self._slot(job["provider_id"]), asyncio.timeout(timeout):
                outputs = await provider.translate_batch(items, request_context)
            accepted, rejected = validate_batch(items, outputs)
        except FatalProviderError:
            raise
        except Exception as error:
            detail = f"Translation timed out ({timeout:g}s)" if isinstance(error, TimeoutError) else str(error)
            detail = (detail or type(error).__name__)[:500]
            # Only pass validation hints into the prompt, never raw HTTP/timeout noise.
            prompt_hint = detail if isinstance(error, TranslationValidationError) else ""
            if len(remaining) > 1:
                center = len(remaining) // 2
                for part in (remaining[:center], remaining[center:]):
                    await self._translate(part, job, document, glossary, provider, attempt=attempt, feedback=prompt_hint)
            else:
                await self._repair(remaining[0], detail, job, document, glossary, provider, attempt, prompt_hint=prompt_hint)
            return

        for unit in remaining:
            output = accepted.get(unit.item.id)
            if output is not None:
                try:
                    parts = split_translation(unit, output)
                except TranslationValidationError as error:
                    rejected[unit.item.id] = str(error)
                else:
                    await self._checkpoint(
                        job, unit, parts, cached_value=(cache_key(unit, context, cache_provider), output)
                    )
        for unit in remaining:
            if error := rejected.get(unit.item.id):
                await self._repair(unit, error, job, document, glossary, provider, attempt, prompt_hint=error)

    async def _repair(self, unit, error, job, document, glossary, provider, attempt, *, prompt_hint=""):
        if attempt < MAX_RETRIES:
            await self._translate([unit], job, document, glossary, provider, attempt + 1, prompt_hint)
        elif len(unit.blocks) > 1 and "original paragraph order" in error:
            # If EN->ZH reordering prevents monotonic splitting of a merged cross-column/page unit,
            # fall back to translating each part individually with preceding context so blocks succeed.
            prev_text = unit.preceding
            for blk in unit.blocks:
                single = _make_unit([blk], prev_text)
                await self._translate([single], job, document, glossary, provider, attempt=1)
                prev_text = blk["source_text"][-650:]
        else:
            await self._checkpoint(job, unit, None, error=error)

    async def _checkpoint(self, job, unit, parts, error=None, cached_value=None, provider_id=None):
        job_id = job["id"]
        provider_id = provider_id or job["provider_id"]

        async def _write(connection):
            notices = []
            await connection.execute("BEGIN IMMEDIATE")
            running = await (await connection.execute(
                "SELECT status FROM translation_jobs WHERE id = ?", (job_id,),
            )).fetchone()
            if not running or running["status"] != "running":
                return None, []
            now = utcnow()
            for index, block in enumerate(unit.blocks):
                translated = parts[index] if parts is not None else None
                observed = (
                    block["id"], block["baseline_updated_at"], block["status"], block["translated_md"], job["block_id"],
                )
                if translated is None:
                    cursor = await connection.execute(
                        """UPDATE blocks SET status = CASE WHEN status IN ('translated', 'edited')
                               THEN status ELSE 'failed' END, error_msg = ?, updated_at = ?
                           WHERE id = ? AND updated_at = ? AND status = ? AND translated_md = ?
                             AND (status != 'edited' OR ? IS NOT NULL)""",
                        (error, now, *observed),
                    )
                else:
                    cursor = await connection.execute(
                        """UPDATE blocks SET translated_md = ?, status = 'translated', provider_id = ?,
                           error_msg = NULL, updated_at = ?
                           WHERE id = ? AND updated_at = ? AND status = ? AND translated_md = ?
                             AND (status != 'edited' OR ? IS NOT NULL)""",
                        (translated, provider_id, now, *observed),
                    )
                # Distinguish manual edit preservation (block became 'edited') from real translation failure.
                current = await (await connection.execute(
                    "SELECT status, translated_md, error_msg FROM blocks WHERE id = ?", (block["id"],),
                )).fetchone()
                manually_edited = cursor.rowcount == 0 and current is not None and current["status"] == "edited"
                failed = translated is None and not manually_edited
                await connection.execute(
                    """UPDATE translation_job_blocks SET status = ?, error_msg = ?, baseline_updated_at = ?
                       WHERE job_id = ? AND block_id = ? AND status = 'pending'""",
                    ("failed" if failed else "done", error if failed else None, now, job_id, block["id"]),
                )
                if current is not None:
                    notices.append(("block_failed" if failed else "block_done", {
                        "block_id": block["id"], "page_no": block["page_no"], **dict(current),
                    }))
            if cached_value:
                await connection.execute(
                    """INSERT INTO translation_memory(cache_key, translated_md, provider_id, created_at)
                       VALUES (?, ?, ?, ?) ON CONFLICT(cache_key) DO UPDATE SET
                       translated_md = excluded.translated_md, provider_id = excluded.provider_id""",
                    (*cached_value, provider_id, now),
                )
            await self._refresh_counts(connection, job_id, max(block["page_no"] for block in unit.blocks))
            snapshot = await _read_job(connection, job_id)
            await connection.commit()
            return snapshot, notices

        snapshot, notices = await self.database.run_write(_write)
        if snapshot is None:
            return
        for event, payload in notices:
            self._publish(job_id, event, payload)
        self._publish(job_id, "progress", snapshot)

    @staticmethod
    async def _refresh_counts(connection, job_id, page=1):
        await connection.execute(
            """UPDATE translation_jobs SET
               completed_blocks = (SELECT COUNT(*) FROM translation_job_blocks WHERE job_id = ? AND status = 'done'),
               failed_blocks = (SELECT COUNT(*) FROM translation_job_blocks WHERE job_id = ? AND status = 'failed'),
               current_page = MAX(current_page, ?), updated_at = ? WHERE id = ?""",
            (job_id, job_id, page, utcnow(), job_id),
        )

    async def _finish(self, job_id, error=None):
        async def _write(connection):
            await connection.execute("BEGIN IMMEDIATE")
            current = await _read_job(connection, job_id)
            if not current or current["status"] != "running":
                return None
            if error:
                await connection.execute(
                    """UPDATE translation_job_blocks SET status = 'failed', error_msg = ?
                       WHERE job_id = ? AND status = 'pending'""",
                    (error[:500], job_id),
                )
            await self._refresh_counts(connection, job_id)
            failed = await (await connection.execute(
                """SELECT error_msg FROM translation_job_blocks WHERE job_id = ? AND status = 'failed' LIMIT 1""",
                (job_id,),
            )).fetchone()
            await connection.execute(
                "UPDATE translation_jobs SET status = ?, error_msg = ?, updated_at = ? WHERE id = ?",
                ("failed" if failed or error else "completed", error or (failed["error_msg"] if failed else None),
                 utcnow(), job_id),
            )
            snapshot = await _read_job(connection, job_id)
            await connection.commit()
            return snapshot

        snapshot = await self.database.run_write(_write)
        if snapshot is not None:
            self._publish(job_id, "job_done", snapshot)
