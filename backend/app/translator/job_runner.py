import asyncio
from collections.abc import AsyncIterator
from contextlib import suppress
from pathlib import Path
from uuid import uuid4

from ..db.models import document_record, utcnow
from .batcher import API_KINDS, batch_units, cache_key, context_for, create_units, preceding_context, split_translation
from .glossary import ANALYSIS_SCHEMA, analysis_prompt, extract_analysis, load_glossary, save_analysis
from .validator import TranslationValidationError, validate_batch

ACTIVE = {"queued", "running", "paused"}
TERMINAL = {"completed", "failed", "cancelled"}
TRANSLATABLE = {"title", "heading", "paragraph", "caption", "footnote", "table", "reference"}
MAX_RETRIES = 2
BATCH_TIMEOUT = 90

READ_JOB = """
SELECT jobs.*, options.pre_analyze, options.block_id, options.instruction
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
        await asyncio.shield(task)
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
        self._gate = asyncio.Lock()
        self._closing = False

    async def startup(self):
        async with self.database.connect() as connection:
            await connection.executescript(Path(__file__).with_name("job_schema.sql").read_text())
            await connection.execute(
                "UPDATE translation_jobs SET status = 'queued', updated_at = ? WHERE status = 'running'",
                (utcnow(),),
            )
            queued = await connection.execute_fetchall(
                """SELECT j.id FROM translation_jobs j JOIN translation_job_options o ON o.job_id = j.id
                   WHERE j.status = 'queued' ORDER BY j.created_at"""
            )
            await connection.commit()
        for row in queued:
            self._start(row["id"])

    async def close(self):
        self._closing = True
        async with self._gate:
            tasks = list(self._tasks.values())
            for task in tasks:
                task.cancel()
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
        pre_analyze=True, block_id=None, instruction="",
    ):
        async with self._gate, self.database.connect() as connection:
            if self._closing:
                raise JobError(503, "Translation worker is shutting down")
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
            await connection.execute(
                """INSERT INTO translation_job_options(job_id, pre_analyze, block_id, instruction)
                   VALUES (?, ?, ?, ?)""",
                (job_id, int(pre_analyze), block_id, instruction),
            )
            await connection.executemany(
                """INSERT INTO translation_job_blocks(job_id, block_id, baseline_updated_at, status)
                   VALUES (?, ?, ?, ?)""",
                [(job_id, *member) for member in members],
            )
            snapshot = await _read_job(connection, job_id)
            async def commit_and_start():
                await connection.commit()
                if pending:
                    self._start(job_id)

            await _await_commit(commit_and_start())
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
        async with self._gate:
            async with self.database.connect() as connection:
                await connection.execute("BEGIN IMMEDIATE")
                job = await _read_job(connection, job_id)
                if job is None:
                    raise JobError(404, "Translation job not found")
                status = job["status"]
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
                    await connection.execute(
                        "UPDATE translation_job_blocks SET status = 'pending', error_msg = NULL "
                        "WHERE job_id = ? AND status = 'failed'",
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
                async def commit_and_control():
                    await connection.commit()
                    if stop:
                        await self._stop(job_id)
                    if start:
                        if status in TERMINAL and (previous := self._tasks.get(job_id)):
                            await asyncio.gather(previous, return_exceptions=True)
                        self._start(job_id)
                    self._publish(job_id, "job_done" if next_status in TERMINAL else "progress", snapshot)

                await _await_commit(commit_and_control())
        return snapshot

    async def stop_document(self, doc_id):
        async with self._gate:
            async with self.database.connect() as connection:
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
            for row in rows:
                job_id = row["id"]
                await self._stop(job_id)
                if job := await self.get_job(job_id):
                    self._publish(job_id, "job_done", job)

    async def events(self, job_id) -> AsyncIterator[tuple[str, dict]]:
        queue = asyncio.Queue(maxsize=128)
        listeners = self._listeners.setdefault(job_id, set())
        listeners.add(queue)
        try:
            job = await self.get_job(job_id)
            if job is None:
                raise JobError(404, "Translation job not found")
            initial = {"job_id": job_id, **job}
            if job["status"] in TERMINAL:
                yield "job_done", initial
                return
            yield "progress", initial
            while True:
                try:
                    async with asyncio.timeout(15):
                        event, payload = await queue.get()
                except TimeoutError:
                    yield "heartbeat", {"job_id": job_id}
                    continue
                yield event, payload
                if event == "job_done":
                    return
        finally:
            listeners.discard(queue)
            if not listeners:
                self._listeners.pop(job_id, None)

    def _publish(self, job_id, event, payload):
        for queue in self._listeners.get(job_id, ()):
            if queue.full():
                queue.get_nowait()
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

    async def _stop(self, job_id):
        if task := self._tasks.get(job_id):
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    @staticmethod
    def _concurrency(provider):
        cap = 16 if provider.kind in API_KINDS else 2
        return max(1, min(cap, provider.concurrency_limit))

    def _slot(self, provider_id):
        return self._slots[provider_id][1]

    def _acquire_provider(self, provider_id, provider):
        count, semaphore = self._slots.get(provider_id, (0, None))
        if semaphore is None:
            semaphore = asyncio.Semaphore(self._concurrency(provider))
        self._slots[provider_id] = (count + 1, semaphore)

    def _release_provider(self, provider_id):
        count, semaphore = self._slots[provider_id]
        if count == 1:
            self._slots.pop(provider_id)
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
        async with self._slot(provider_id), asyncio.timeout(BATCH_TIMEOUT):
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
        async with self.database.connect() as connection:
            cursor = await connection.execute(
                "UPDATE translation_jobs SET status = 'running', updated_at = ? WHERE id = ? AND status = 'queued'",
                (utcnow(), job_id),
            )
            snapshot = await _read_job(connection, job_id) if cursor.rowcount else None
            await connection.commit()
        return snapshot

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
        job = None
        error = None
        try:
            job = await self._start_running(job_id)
            if job is None:
                return
            self._publish(job_id, "progress", job)
            document = await self._document(job["doc_id"])
            provider = await self.resolve_provider(job["provider_id"])
            self._acquire_provider(job["provider_id"], provider)
            blocks = await self._full_content(job["doc_id"])
            if job["pre_analyze"] and not document["meta"].get("paper_brief"):
                with suppress(Exception):
                    analysis = await self._analysis(document, job["provider_id"], provider, blocks)
                    document["meta"]["paper_brief"] = analysis["paper_brief"]
            glossary = await load_glossary(self.database, job["doc_id"])
            pending = await self._pending(job_id)
            units = create_units(pending, preceding_context(blocks))
            window = []
            for batch in batch_units(units, provider.kind):
                window.append(batch)
                if len(window) >= self._concurrency(provider):
                    await self._translate_window(window, job, document, glossary, provider)
                    window.clear()
            if window:
                await self._translate_window(window, job, document, glossary, provider)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            error = str(exc) or type(exc).__name__
        finally:
            if provider is not None:
                self._release_provider(job["provider_id"])
                with suppress(Exception):
                    await provider.aclose()
        if job is not None:
            await self._finish(job_id, error)

    async def _translate_window(self, window, job, document, glossary, provider):
        async with asyncio.TaskGroup() as tasks:
            for batch in window:
                tasks.create_task(self._translate(batch, job, document, glossary, provider))

    async def _cached(self, key):
        async with self.database.connect() as connection:
            return await (await connection.execute(
                "SELECT translated_md, provider_id FROM translation_memory WHERE cache_key = ?",
                (key,),
            )).fetchone()

    async def _translate(self, batch, job, document, glossary, provider, attempt=0, feedback=""):
        context = context_for(document, job, batch, glossary)
        remaining = []
        for unit in batch:
            key = cache_key(unit, context)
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
        try:
            items = [unit.item for unit in remaining]
            async with self._slot(job["provider_id"]), asyncio.timeout(BATCH_TIMEOUT):
                outputs = await provider.translate_batch(items, request_context)
            accepted, rejected = validate_batch(items, outputs)
        except Exception as error:
            detail = "Translation timed out" if isinstance(error, TimeoutError) else str(error)
            detail = (detail or type(error).__name__)[:500]
            if len(remaining) > 1:
                center = len(remaining) // 2
                for part in (remaining[:center], remaining[center:]):
                    await self._translate(part, job, document, glossary, provider, feedback=detail)
            else:
                await self._repair(remaining[0], detail, job, document, glossary, provider, attempt)
            return

        for unit in remaining:
            output = accepted.get(unit.item.id)
            if output is not None:
                try:
                    parts = split_translation(unit, output)
                except TranslationValidationError as error:
                    rejected[unit.item.id] = str(error)
                else:
                    await self._checkpoint(job, unit, parts, cached_value=(cache_key(unit, context), output))
        for unit in remaining:
            if error := rejected.get(unit.item.id):
                await self._repair(unit, error, job, document, glossary, provider, attempt)

    async def _repair(self, unit, error, job, document, glossary, provider, attempt):
        if attempt < MAX_RETRIES:
            await self._translate([unit], job, document, glossary, provider, attempt + 1, error)
        else:
            await self._checkpoint(job, unit, None, error=error)

    async def _checkpoint(self, job, unit, parts, error=None, cached_value=None, provider_id=None):
        job_id = job["id"]
        provider_id = provider_id or job["provider_id"]
        notices = []
        async with self.database.connect() as connection:
            await connection.execute("BEGIN IMMEDIATE")
            running = await (await connection.execute(
                "SELECT status FROM translation_jobs WHERE id = ?", (job_id,),
            )).fetchone()
            if not running or running["status"] != "running":
                return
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
                failed = translated is None and cursor.rowcount > 0
                await connection.execute(
                    """UPDATE translation_job_blocks SET status = ?, error_msg = ?, baseline_updated_at = ?
                       WHERE job_id = ? AND block_id = ? AND status = 'pending'""",
                    ("failed" if failed else "done", error if failed else None, now, job_id, block["id"]),
                )
                result = await (await connection.execute(
                    "SELECT status, translated_md, error_msg FROM blocks WHERE id = ?", (block["id"],),
                )).fetchone()
                if result is not None:
                    notices.append(("block_failed" if failed else "block_done", {
                        "block_id": block["id"], "page_no": block["page_no"], **dict(result),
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
        async with self.database.connect() as connection:
            await connection.execute("BEGIN IMMEDIATE")
            current = await _read_job(connection, job_id)
            if not current or current["status"] != "running":
                return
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
        self._publish(job_id, "job_done", snapshot)
