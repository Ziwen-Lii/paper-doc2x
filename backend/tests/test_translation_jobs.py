import asyncio
import json
from contextlib import asynccontextmanager

from backend.app.db.database import Database
from backend.app.db.models import utcnow
from backend.app.providers.base import Provider, TranslateOutput
from backend.app.translator.job_runner import JobRunner
from backend.app.translator.validator import PLACEHOLDER


class Model(Provider):
    kind = "openai_compat"
    concurrency_limit = 1

    def __init__(self, answer=None):
        super().__init__({})
        self.calls = []
        self.analysis_calls = 0
        self.closed = 0
        self.answer = answer

    async def generate(self, prompt, schema=None, *, section=""):
        self.analysis_calls += 1
        return json.dumps({
            "paper_brief": "A method that estimates the input response.",
            "glossary": [{"source_term": "input response", "target_term": "输入响应"}],
        }, ensure_ascii=False)

    async def translate_batch(self, items, context):
        self.calls.append((items, context))
        if self.answer:
            value = await self.answer(items, context)
            if value is not None:
                return value
        return [TranslateOutput(id=item.id, zh="测量 " + " ".join(PLACEHOLDER.findall(item.text))) for item in items]

    async def aclose(self):
        self.closed += 1


@asynccontextmanager
async def _runner(database, model):
    async def resolve(_):
        return model

    runner = JobRunner(database, resolve)
    await runner.startup()
    try:
        yield runner
    finally:
        await runner.close()


async def _database(tmp_path):
    database = Database(tmp_path)
    await database.initialize()
    return database


async def _paper(database, doc_id, parts):
    now = utcnow()
    async with database.connect() as connection:
        await connection.execute(
            """INSERT INTO documents(id, title, filename, file_hash, page_count, status, created_at, updated_at)
               VALUES (?, 'Test', 'test.pdf', 'test', 2, 'parsed', ?, ?)""",
            (doc_id, now, now),
        )
        orders = {}
        for number, options in enumerate(parts):
            if isinstance(options, str):
                options = {"text": options}
            page = options.get("page", 1)
            order = orders.get(page, 0)
            orders[page] = order + 1
            await connection.execute(
                """INSERT INTO blocks(id, doc_id, page_no, order_idx, bbox_json, block_type, section_path, source_text,
                   source_md, merge_group_id, merge_part, status, translated_md, updated_at)
                   VALUES (?, ?, ?, ?, '[0,0,100,100]', ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    f"{doc_id}-{number}", doc_id, page, order, options.get("type", "paragraph"),
                    options.get("section", "Methods"), options["text"], options["text"],
                    options.get("group"), options.get("part", 0), options.get("status", "pending"),
                    options.get("translation", ""), now,
                ),
            )
        await connection.commit()


async def _create(runner, doc_id, **options):
    return await runner.create_job(
        doc_id, 1, options.pop("page_end", 2), "test-provider", "academic_fluent",
        options.pop("skip_references", True), pre_analyze=options.pop("pre_analyze", False), **options,
    )


async def _finished(runner, job_id):
    async with asyncio.timeout(5):
        async for name, data in runner.events(job_id):
            if name == "job_done":
                return data
    raise AssertionError("The translation job did not finish")


async def _blocks(database, doc_id):
    async with database.connect() as connection:
        rows = await connection.execute_fetchall(
            "SELECT * FROM blocks WHERE doc_id = ? ORDER BY page_no, order_idx", (doc_id,),
        )
    return [dict(row) for row in rows]


async def test_placeholder_loss_repairs_only_the_invalid_block(tmp_path):
    database = await _database(tmp_path)
    await _paper(database, "repair", ["The formula is [[MATH_0]].", "The citation is [[CITE_0]]."])

    async def answer(items, context):
        if len(items) == 2:
            return [
                TranslateOutput(id=items[0].id, zh="公式被省略了。"),
                TranslateOutput(id=items[1].id, zh="请参见 [[CITE_0]]。"),
            ]
        return None

    model = Model(answer)
    async with _runner(database, model) as runner:
        job = await _create(runner, "repair")
        result = await _finished(runner, job["id"])
    assert (result["status"], result["completed_blocks"], result["failed_blocks"]) == ("completed", 2, 0)
    assert [[item.id for item in call] for call, _ in model.calls] == [["repair-0", "repair-1"], ["repair-0"]]
    assert "Missing placeholder [[MATH_0]]" in model.calls[1][1].instruction
    blocks = await _blocks(database, "repair")
    assert "[[MATH_0]]" in blocks[0]["translated_md"]
    assert "[[CITE_0]]" in blocks[1]["translated_md"]


async def test_pause_checkpoints_survive_restart_and_resume(tmp_path):
    database = await _database(tmp_path)
    await _paper(database, "resume", [
        {"text": "A complete first section.", "section": "First"},
        {"text": "The second page requires processing [[MATH_0]].", "section": "Second", "page": 2},
    ])
    second_started = asyncio.Event()
    allow_second = asyncio.Event()

    async def answer(items, context):
        if items[0].id == "resume-1":
            second_started.set()
            await allow_second.wait()

    model = Model(answer)
    async with _runner(database, model) as runner:
        job = await _create(runner, "resume")
        async with asyncio.timeout(5):
            await second_started.wait()
        paused = await runner.control(job["id"], "pause")
        assert (paused["status"], paused["completed_blocks"], paused["failed_blocks"]) == ("paused", 1, 0)
        assert [block["status"] for block in await _blocks(database, "resume")] == ["translated", "pending"]

    async with _runner(database, model) as restarted:
        assert (await restarted.get_job(job["id"]))["status"] == "paused"
        allow_second.set()
        await restarted.control(job["id"], "resume")
        result = await _finished(restarted, job["id"])
    assert (result["status"], result["completed_blocks"], result["current_page"]) == ("completed", 2, 2)
    assert [call[0].id for call, _ in model.calls] == ["resume-0", "resume-1", "resume-1"]
    assert model.closed == 2


async def test_translation_memory_hit_and_glossary_context(tmp_path):
    database = await _database(tmp_path)
    text = "The input response uses [[MATH_0]]."
    for doc in ("first", "second", "third"):
        await _paper(database, doc, [text])
    model = Model()
    async with _runner(database, model) as runner:
        first = await _create(runner, "first", pre_analyze=True)
        assert (await _finished(runner, first["id"]))["status"] == "completed"
        await runner.extract_glossary("second", "test-provider")
        second = await _create(runner, "second")
        assert (await _finished(runner, second["id"]))["status"] == "completed"
        assert len(model.calls) == 1
        third = await _create(runner, "third")
        assert (await _finished(runner, third["id"]))["status"] == "completed"
    assert model.analysis_calls == 2
    assert model.calls[0][1].glossary == {"input response": "输入响应"}
    assert model.calls[0][1].paper_brief.startswith("A method")
    assert model.calls[1][1].glossary == {}
    assert (await _blocks(database, "first"))[0]["translated_md"] == (await _blocks(database, "second"))[0]["translated_md"]


async def test_cross_page_merge_restores_each_blocks_original_placeholder_names(tmp_path):
    database = await _database(tmp_path)
    await _paper(database, "merged", [
        {"text": "The term [[MATH_0]] with", "group": "joined"},
        {"text": "the second term [[MATH_0]] is evaluated.", "group": "joined", "part": 1, "page": 2},
    ])

    async def answer(items, context):
        item = items[0]
        assert PLACEHOLDER.findall(item.text) == ["[[MATH_0]]", "[[MATH_1]]"]
        return [TranslateOutput(id=item.id, zh="该项 [[MATH_0]]，与后一项 [[MATH_1]] 一同计算。")]

    model = Model(answer)
    async with _runner(database, model) as runner:
        job = await _create(runner, "merged")
        assert (await _finished(runner, job["id"]))["completed_blocks"] == 2
    assert len(model.calls) == 1
    assert all(
        PLACEHOLDER.findall(block["translated_md"]) == ["[[MATH_0]]"]
        for block in await _blocks(database, "merged")
    )


async def test_provider_result_preserves_a_manual_edit_during_translation(tmp_path):
    database = await _database(tmp_path)
    await _paper(database, "edited", ["The formula uses [[MATH_0]]."])
    started, allow_finish = asyncio.Event(), asyncio.Event()

    async def answer(items, context):
        started.set()
        await allow_finish.wait()

    model = Model(answer)
    async with _runner(database, model) as runner:
        job = await _create(runner, "edited")
        async with asyncio.timeout(5):
            await started.wait()
        async with database.connect() as connection:
            await connection.execute(
                "UPDATE blocks SET status = 'edited', translated_md = ? WHERE id = 'edited-0'",
                ("人工修订 [[MATH_0]]。",),
            )
            await connection.commit()
        allow_finish.set()
        assert (await _finished(runner, job["id"]))["completed_blocks"] == 1
    [block] = await _blocks(database, "edited")
    assert (block["status"], block["translated_md"]) == ("edited", "人工修订 [[MATH_0]]。")


async def test_retry_failed_excludes_manual_skips_and_retains_completed_blocks(tmp_path):
    database = await _database(tmp_path)
    await _paper(database, "retry", [
        "Successful prose.",
        "A formula is [[MATH_0]].",
        {"text": "Intentionally skipped prose.", "status": "skipped"},
        {"text": "A Bibliography Entry.", "type": "reference", "status": "skipped"},
    ])
    corrected = False

    async def answer(items, context):
        if not corrected:
            return [TranslateOutput(id=item.id, zh="文本") for item in items]

    model = Model(answer)
    async with _runner(database, model) as runner:
        job = await _create(runner, "retry", skip_references=False)
        failed = await _finished(runner, job["id"])
        assert (failed["status"], failed["total_blocks"], failed["completed_blocks"], failed["failed_blocks"]) == (
            "failed", 3, 2, 1
        )
        corrected = True
        await runner.control(job["id"], "retry-failed")
        result = await _finished(runner, job["id"])
    assert result["status"] == "completed"
    assert [item.id for item in model.calls[-1][0]] == ["retry-1"]
    assert len(model.calls) == 4
    statuses = [block["status"] for block in await _blocks(database, "retry")]
    assert statuses == ["translated", "translated", "skipped", "translated"]
