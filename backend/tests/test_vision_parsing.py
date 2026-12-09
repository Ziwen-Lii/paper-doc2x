import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from httpx import ASGITransport, AsyncClient
import pytest

from backend.app.main import app
from backend.app.providers.codex_adapter import CodexAppServerProvider, CodexExecProvider
from backend.tests.test_document_api import sample_pdf


class FakeVisionProvider:
    kind = "codex_app_server"
    concurrency_limit = 1

    async def vision_ocr(self, image_path: Path, mode: str) -> str:
        assert image_path.is_file()
        assert mode == "page"
        return json.dumps({
            "blocks": [
                {"type": "heading", "markdown": "1 Vision Section"},
                {"type": "paragraph", "markdown": "Consider $g_t = \\nabla_w L_t(w)$ [1]."},
                {"type": "display_math", "markdown": "$$S_{t+1} = U(S_t, B_t, \\mathcal{F}_t)$$"},
                {"type": "table", "markdown": "| A | B |\n| --- | --- |\n| 1 | 2 |"},
            ]
        })

    async def aclose(self):
        pass


async def test_codex_vision_ocr_attaches_image(monkeypatch, tmp_path: Path):
    img = tmp_path / "crop.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n")

    recorded = {}

    async def fake_exec_generate(self, prompt, schema=None, *, section="", image_path=None):
        recorded["exec_prompt"] = prompt
        recorded["exec_schema"] = schema
        recorded["exec_image"] = image_path
        return '{"blocks":[{"type":"paragraph","markdown":"ok"}]}'

    async def fake_app_generate(self, prompt, schema=None, *, section="", image_path=None):
        recorded["app_prompt"] = prompt
        recorded["app_schema"] = schema
        recorded["app_image"] = image_path
        return r"\alpha + \beta"

    monkeypatch.setattr(CodexExecProvider, "generate", fake_exec_generate)
    monkeypatch.setattr(CodexAppServerProvider, "generate", fake_app_generate)

    exec_provider = CodexExecProvider({})
    out_page = await exec_provider.vision_ocr(img, "page")
    assert "blocks" in out_page
    assert recorded["exec_image"] == img
    assert recorded["exec_schema"]["required"] == ["blocks"]

    app_provider = CodexAppServerProvider({})
    out_formula = await app_provider.vision_ocr(img, "formula")
    assert out_formula == r"\alpha + \beta"
    assert recorded["app_image"] == img
    assert recorded["app_schema"] is None


async def test_vision_reparse_page_endpoint(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("PAPER_DOC2X_DATA", str(tmp_path))

    async def fake_resolve(database, requested_id=None):
        return FakeVisionProvider()

    monkeypatch.setattr("backend.app.api.routes_docs.resolve_vision_provider", fake_resolve)

    async with app.router.lifespan_context(app), AsyncClient(
        transport=ASGITransport(app=app), base_url="http://127.0.0.1"
    ) as client:
        upload = await client.post("/api/docs/upload", files={"file": ("vision.pdf", sample_pdf(1), "application/pdf")})
        assert upload.status_code == 202
        doc_id = upload.json()["id"]
        for _ in range(100):
            doc = (await client.get(f"/api/docs/{doc_id}")).json()
            if doc["status"] == "parsed":
                break
            import asyncio
            await asyncio.sleep(0.02)
        assert doc["status"] == "parsed"

        reparsed = await client.post(f"/api/docs/{doc_id}/pages/1/vision-reparse", json={})
        assert reparsed.status_code == 200, reparsed.text
        blocks = reparsed.json()["blocks"]
        types = [b["block_type"] for b in blocks]
        assert "heading" in types
        assert "display_math" in types
        assert "table" in types
        math_blk = next(b for b in blocks if b["block_type"] == "display_math")
        assert "$$S_{t+1}" in math_blk["source_md"]
        para_blk = next(b for b in blocks if b["block_type"] == "paragraph")
        assert "[[MATH_0]]" in para_blk["source_md"]
        assert "[[CITE_0]]" in para_blk["source_md"]


async def test_vision_upload_preserves_section_and_merge_across_pages(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("PAPER_DOC2X_DATA", str(tmp_path))
    page_blocks = {
        "page_1": [
            {"type": "heading", "markdown": "1 Introduction"},
            {"type": "paragraph", "markdown": "The method performs"},
        ],
        "page_2": [
            {"type": "paragraph", "markdown": "segmentation in two passes."},
            {"type": "heading", "markdown": "1.1 Details"},
            {"type": "paragraph", "markdown": "The second pass refines the result."},
        ],
    }

    class TwoPageVisionProvider(FakeVisionProvider):
        async def vision_ocr(self, image_path: Path, mode: str) -> str:
            assert mode == "page" and image_path.is_file()
            return json.dumps({"blocks": page_blocks[image_path.stem]})

    def fake_build(profile):
        assert profile["concurrency_limit"] == 2
        assert profile["config"]["model"] == "gpt-6-luna"
        return TwoPageVisionProvider()

    monkeypatch.setattr("backend.app.api.routes_docs.build_provider", fake_build)
    async with app.router.lifespan_context(app), AsyncClient(
        transport=ASGITransport(app=app), base_url="http://127.0.0.1",
    ) as client:
        profile = await client.post("/api/providers", json={
            "name": "Luna Fast", "kind": "codex_app_server", "is_default": True, "concurrency_limit": 2,
            "config": {"model": "gpt-6-luna", "reasoning_effort": "medium", "service_tier": "priority"},
        })
        assert profile.status_code == 201, profile.text
        response = await client.post(
            "/api/docs/upload",
            files={"file": ("vision.pdf", sample_pdf(2), "application/pdf")},
        )
        assert response.status_code == 202, response.text
        assert response.json()["parse_mode"] == "vision_vlm"
        address = f"/api/docs/{response.json()['id']}"
        async with asyncio.timeout(8):
            while (doc := (await client.get(address)).json())["status"] in {"uploaded", "parsing"}:
                await asyncio.sleep(0.02)
        assert doc["status"] == "parsed", doc.get("meta")

        first = (await client.get(f"{address}/pages/1")).json()["blocks"]
        second = (await client.get(f"{address}/pages/2")).json()["blocks"]
        assert [b["section_path"] for b in first] == ["1 Introduction"] * 2
        assert [b["section_path"] for b in second] == [
            "1 Introduction",
            "1 Introduction / 1.1 Details",
            "1 Introduction / 1.1 Details",
        ]
        assert first[1]["merge_group_id"]
        assert first[1]["merge_group_id"] == second[0]["merge_group_id"]
        assert (first[1]["merge_part"], second[0]["merge_part"]) == (0, 1)


def test_vision_hydrates_sparse_heading_levels_from_native_path():
    from backend.app.parser.vision_parser import _build_vision_blocks

    blocks = _build_vision_blocks(
        [
            {"type": "heading", "markdown": "1.1.2 Next Method"},
            {"type": "paragraph", "markdown": "This sibling should retain only its true ancestor."},
        ],
        3, 595, 842, [],
        section_path="1 Methods / 1.1.1 Previous Method",
    )

    assert [block["section_path"] for block in blocks] == ["1 Methods / 1.1.2 Next Method"] * 2


def test_vision_inherits_reference_skip_and_resumes_appendix():
    from backend.app.parser.vision_parser import _build_vision_blocks

    blocks = _build_vision_blocks(
        [
            {"type": "paragraph", "markdown": "Doe, J. 2024. Reference continuation."},
            {"type": "heading", "markdown": "Title of the cited work."},
            {"type": "heading", "markdown": "## A Implementation Details"},
            {"type": "paragraph", "markdown": "The appendix returns to translatable prose."},
        ],
        3, 595, 842, [],
        section_path="References",
    )

    assert [(b["block_type"], b["status"], b["section_path"]) for b in blocks] == [
        ("reference", "skipped", "References"),
        ("reference", "skipped", "References"),
        ("heading", "pending", "A Implementation Details"),
        ("paragraph", "pending", "A Implementation Details"),
    ]


def test_vision_respects_explicit_empty_section_state():
    from backend.app.parser.pdf_pipeline import SectionState
    from backend.app.parser.vision_parser import _build_vision_blocks

    state = SectionState()
    state.seed_path("")
    blocks = _build_vision_blocks(
        [{"type": "paragraph", "markdown": "Opening text before the first heading."}],
        1, 595, 842, [],
        section_path="1 Introduction",
        state=state,
    )

    assert blocks[0]["section_path"] == ""


def test_vision_reference_only_page_retains_mixed_appendix_for_parsing():
    from backend.app.parser.vision_parser import is_reference_only_page

    references = [{"block_type": "reference"} for _ in range(10)]
    assert is_reference_only_page({"blocks": [{"block_type": "heading", "source_text": "References"}, *references[:1]]})
    assert not is_reference_only_page({"blocks": references + [
        {"block_type": "heading", "source_text": "A Implementation Details"},
    ]})
    assert not is_reference_only_page({"blocks": []})
