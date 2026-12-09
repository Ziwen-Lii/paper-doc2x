import asyncio
import json
from pathlib import Path

from httpx import ASGITransport, AsyncClient
from openpyxl import load_workbook
import pymupdf
import pytest

from backend.app.exporters.common import ExportSource
from backend.app.exporters.tabular import translated_rows
from backend.app.exporters.xlsx_export import export_xlsx
from backend.app.main import app
from backend.app.parser.math_guard import extract_text, protect_inline
from backend.app.parser.vision_parser import _parse_markdown_table, is_reference_only_page
from backend.app.providers.api_common import normalize_chat_messages
from backend.app.providers.base import BatchContext, FatalProviderError, Provider, ProviderHealth, TranslateItem, extract_json
from backend.app.tools.qa_chat import CitationStream, retrieve
from backend.app.translator.job_runner import JobRunner


def test_math_guard_fixes_hyphens_double_scripts_intervals_and_currency():
    # Line-wrap hyphen removed; compound prefix kept.
    wrapped = [
        {"bbox": [0, 0, 100, 12], "spans": [{"text": "continual self-evolu-", "size": 10.0, "font": "Times", "flags": 0, "bbox": [0, 0, 100, 12]}]},
        {"bbox": [0, 14, 100, 26], "spans": [{"text": "tion improves multi-", "size": 10.0, "font": "Times", "flags": 0, "bbox": [0, 14, 100, 26]}]},
        {"bbox": [0, 28, 100, 40], "spans": [{"text": "step planning.", "size": 10.0, "font": "Times", "flags": 0, "bbox": [0, 28, 100, 40]}]},
    ]
    text, _, _ = extract_text(wrapped)
    assert "self-evolution" in text
    assert "multi-step" in text

    # Adjacent same-mark subscripts coalesce into a single valid subscript (no C_{1:}_{h}).
    sub_line = [
        {"bbox": [0, 0, 120, 14], "spans": [
            {"text": "We compute C", "size": 10.0, "font": "Times", "flags": 0, "bbox": [0, 2, 60, 12], "origin": [0, 10]},
            {"text": "1:", "size": 7.0, "font": "Times", "flags": 0, "bbox": [60, 6, 70, 13], "origin": [60, 13]},
            {"text": "h", "size": 7.0, "font": "Times", "flags": 0, "bbox": [70, 6, 76, 13], "origin": [70, 13]},
            {"text": " quickly.", "size": 10.0, "font": "Times", "flags": 0, "bbox": [76, 2, 120, 12], "origin": [76, 10]},
        ]}
    ]
    sub_text, sub_frags, _ = extract_text(sub_line)
    sub_md, sub_tokens = protect_inline(sub_text, sub_frags)
    assert any("_{1:h}" in val for val in sub_tokens.values())
    assert not any("}_{" in val for val in sub_tokens.values())

    # Explicit math interval not hijacked by citation regex; currency untouched.
    md, tokens = protect_inline("We sample $x \\in [0, 1]$ with budget $10 million and cite [1].", [])
    assert "$10 million" in md
    assert any(r"$x \in [0, 1]$" == val for val in tokens.values())
    assert any("[1]" == val for val in tokens.values())


def test_extract_json_handles_think_tags_fences_and_multiple_objects():
    raw = '<think>reasoning {"noise": 1}</think>\n```json\n{"items": [{"id": "b1", "zh": "你好"}]}\n```'
    assert extract_json(raw) == {"items": [{"id": "b1", "zh": "你好"}]}

    multi = '{"draft": true} {"items": [{"id": "b1", "zh": "最终结果"}]}'
    assert extract_json(multi)["items"][0]["zh"] == "最终结果"


@pytest.mark.parametrize("caption", ["", "表 2：实验指标\n\n"])
def test_tabular_math_pipes_and_xlsx_bilingual_vs_target(tmp_path: Path, caption: str):
    block = {
        "page_no": 1,
        "block_type": "table",
        "table": [["Metric", "Formula"], ["Loss", "$P(y|x)$"]],
        "translated_md": caption + "| 指标 | 公式 |\n| -- | -- |\n| 损失 | [[MATH_0]] |",
        "placeholders": {"[[MATH_0]]": "$P(y|x)$"},
    }
    rows = translated_rows(block, block["table"])
    assert rows == [["指标", "公式"], ["损失", "$P(y|x)$"]]

    zh_path = tmp_path / "zh.xlsx"
    export_xlsx(ExportSource({}, tmp_path / "dummy.pdf", [block], bilingual=False), zh_path)
    wb = load_workbook(zh_path)
    assert wb.active["A1"].value == "指标"
    assert wb.active["B2"].value == "$P(y|x)$"
    wb.close()

    bi_path = tmp_path / "bi.xlsx"
    export_xlsx(ExportSource({}, tmp_path / "dummy.pdf", [block], bilingual=True), bi_path)
    wb2 = load_workbook(bi_path)
    assert wb2.active["A1"].value == "Metric"
    assert wb2.active["A4"].value == "指标"
    wb2.close()


def test_vision_table_pipes_and_reference_only_detection():
    md = "| Norm | Value |\n| --- | --- |\n| $|x|$ | $a \\| b$ |"
    rows = _parse_markdown_table(md)
    assert rows == [["Norm", "Value"], ["$|x|$", r"$a \| b$"]]

    ref_page = {"blocks": [{"block_type": "reference"} for _ in range(5)]}
    body_page = {"blocks": [{"block_type": "paragraph"} for _ in range(5)]}
    assert is_reference_only_page(ref_page) is True
    assert is_reference_only_page(body_page) is False


def test_chat_citations_multipage_cross_lingual_and_role_normalization():
    stream = CitationStream({1, 2})
    assert stream.feed("见 [p.1, p.2, p.99] 及 [ p.") == "见 [p.1] [p.2] 及 "
    assert stream.feed("3", final=True) == ""
    assert stream.found == {1, 2}

    # Chinese query on untranslated English paper returns broad coverage instead of only 3 blocks.
    blocks = [
        {"id": f"b{i}", "page_no": (i // 2) + 1, "block_type": "paragraph", "source_text": f"English method section {i}."}
        for i in range(10)
    ]
    excerpts = retrieve(blocks, "这篇论文的方法是什么？", limit=6)
    assert len(excerpts) == 6

    normalized = normalize_chat_messages([
        {"role": "assistant", "content": "leading"},
        {"role": "user", "content": "q1"},
        {"role": "user", "content": "q2"},
        {"role": "assistant", "content": "a1"},
        {"role": "assistant", "content": "a2"},
    ])
    assert [m["role"] for m in normalized] == ["user", "assistant"]
    assert "q1" in normalized[0]["content"] and "q2" in normalized[0]["content"]


async def test_fatal_provider_error_circuit_breaks_without_retries(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("PAPER_DOC2X_DATA", str(tmp_path))
    calls = 0

    class BrokenProvider(Provider):
        kind = "openai_compat"
        concurrency_limit = 2

        async def healthcheck(self) -> ProviderHealth:
            return ProviderHealth(ok=False, message="401")

        async def translate_batch(self, items: list[TranslateItem], context: BatchContext):
            nonlocal calls
            calls += 1
            raise FatalProviderError("HTTP 401 Unauthorized: invalid API key")

    with pymupdf.open() as pdf:
        for i in range(2):
            page = pdf.new_page(width=595, height=842)
            page.insert_text((72, 120), f"Paragraph one on page {i + 1} with enough content to translate.")
            page.insert_text((72, 200), f"Paragraph two on page {i + 1} with enough content to translate.")
        raw_pdf = pdf.tobytes()

    async with app.router.lifespan_context(app), AsyncClient(
        transport=ASGITransport(app=app), base_url="http://127.0.0.1"
    ) as client:
        prov = await client.post("/api/providers", json={
            "name": "Bad Key", "kind": "openai_compat", "config": {"model": "m"}, "is_default": True,
        })
        assert prov.status_code == 201
        upload = await client.post("/api/docs/upload", files={"file": ("paper.pdf", raw_pdf, "application/pdf")})
        doc_id = upload.json()["id"]
        for _ in range(100):
            doc = (await client.get(f"/api/docs/{doc_id}")).json()
            if doc["status"] == "parsed":
                break
            await asyncio.sleep(0.02)

        app.state.job_runner = JobRunner(app.state.database, lambda _pid: asyncio.sleep(0, result=BrokenProvider({})))
        job = (await client.post(f"/api/docs/{doc_id}/jobs", json={"pre_analyze": False})).json()
        for _ in range(100):
            state = (await client.get(f"/api/jobs/{job['id']}")).json()
            if state["status"] in ("failed", "completed"):
                break
            await asyncio.sleep(0.02)
        assert state["status"] == "failed"
        assert "401" in (state["error_msg"] or "")
        assert calls == 1  # Circuit broke immediately on FatalProviderError


async def test_concurrent_vision_upload_and_outline_status_filter(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("PAPER_DOC2X_DATA", str(tmp_path))
    in_flight = 0
    max_in_flight = 0

    class ParallelVisionProvider:
        kind = "codex_app_server"
        concurrency_limit = 3
        timeout = 30.0

        async def vision_ocr(self, image_path: Path, mode: str) -> str:
            nonlocal in_flight, max_in_flight
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
            await asyncio.sleep(0.05)
            in_flight -= 1
            return json.dumps({
                "blocks": [
                    {"type": "title", "markdown": "Concurrent Vision Paper"},
                    {"type": "paragraph", "markdown": "Body text parsed cleanly with $x^2$."},
                ]
            })

        async def aclose(self):
            pass

    async def fake_resolve(database, requested_id=None):
        return ParallelVisionProvider()

    monkeypatch.setattr("backend.app.api.routes_docs.resolve_vision_provider", fake_resolve)

    with pymupdf.open() as pdf:
        for i in range(3):
            page = pdf.new_page(width=595, height=842)
            page.insert_text((72, 120), f"Raw page {i + 1} content.")
        raw_pdf = pdf.tobytes()

    async with app.router.lifespan_context(app), AsyncClient(
        transport=ASGITransport(app=app), base_url="http://127.0.0.1"
    ) as client:
        upload = await client.post(
            "/api/docs/upload",
            files={"file": ("no_meta_title.pdf", raw_pdf, "application/pdf")},
            data={"parse_mode": "vision_vlm"},
        )
        assert upload.status_code == 202
        doc_id = upload.json()["id"]
        for _ in range(120):
            doc = (await client.get(f"/api/docs/{doc_id}")).json()
            if doc["status"] in ("parsed", "parse_failed"):
                break
            await asyncio.sleep(0.02)
        assert doc["status"] == "parsed", doc
        assert doc["title"] == "Concurrent Vision Paper"
        assert max_in_flight >= 2

        pending_items = (await client.get(f"/api/docs/{doc_id}/outline?status=pending")).json()
        assert any(item["block_type"] == "paragraph" for item in pending_items)


def test_export_latex_validated_math_and_pdf_layout_macros_and_italic():
    from backend.app.exporters.latex_zip import _inline, _validated_math
    from backend.app.exporters.pdf_layout import _inline_html

    # Valid amsmath display equations with \mathcal, \qquad, \begin{aligned} pass validation.
    eq = r"\begin{aligned} \mathcal{M}_t &= \Phi_\theta(\mathcal{M}_0, \mathcal{H}_t), \qquad \mathcal{M}_{t+1} = \Psi_\theta(\mathcal{M}_t, z_{t+1}) \end{aligned}"
    assert _validated_math(eq, display=True) is not None
    # Dangerous TeX commands remain strictly blocked.
    assert _validated_math(r"\input{/etc/passwd}", display=True) is None
    assert _inline("This is *italic* and **bold**.") == r"This is \emph{italic} and \textbf{bold}."

    # pdf_layout renders nested \widehat{\mathcal{M}}_t without literal "widehat" and renders *italic*.
    html = _inline_html(r"条件为 *反事实保真性* 且 $\widehat{\mathcal{M}}_t = \Gamma(\mathcal{M}_t, \mathcal{F})$。")
    assert "widehat" not in html
    assert "<em>反事实保真性</em>" in html


async def test_model_discovery_endpoint_and_job_model_override(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("PAPER_DOC2X_DATA", str(tmp_path))

    async with app.router.lifespan_context(app), AsyncClient(
        transport=ASGITransport(app=app), base_url="http://127.0.0.1"
    ) as client:
        # Preset discovery works even without network / API key.
        resp = await client.post("/api/providers/discover-models", json={"kind": "anthropic", "config": {}})
        assert resp.status_code == 200
        body = resp.json()
        assert any("claude" in m["id"] for m in body["models"])

        # Provider /models endpoint works for saved profile.
        created = await client.post("/api/providers", json={
            "name": "AGY", "kind": "agy_print", "config": {"model": "gemini-4-hydrogen-low"}, "is_default": True,
        })
        assert created.status_code == 201
        pid = created.json()["id"]
        listed = await client.get(f"/api/providers/{pid}/models")
        assert listed.status_code == 200
        assert any(m["id"] == "gemini-4-hydrogen-low" for m in listed.json()["models"])

