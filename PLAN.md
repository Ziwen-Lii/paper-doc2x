# Paper-Doc2X Local WebApp — Engineering & Implementation Plan (For Codex)

> **Goal**: Build a lightweight, local-first academic paper PDF parsing & translation WebApp modeled after [Doc2X](https://doc2x.noedgeai.com/), supporting **up to 100-page academic PDFs** with bilingual sync reading, formula/layout preservation, multi-format export, and dual translation backends: **Standard LLM APIs** AND **MCP / Local Agent CLIs (`codex`, `agy`, custom MCP servers)**.

---

## 0. Verified Local Environment & Hard Constraints

All architecture choices below are tailored to the verified host environment:

- **Host Hardware**: macOS `arm64`, **8 GB Unified Memory** (`hw.memsize = 8589934592`).
  - **Hard Constraint**: Do NOT load heavy PyTorch/VLM models in memory by default. Never cache full-page rendered bitmaps for all 100 pages in RAM (backend or frontend). Use streaming page-by-page parsing, disk-backed cropped assets, SQLite WAL persistence, and virtualized frontend canvas rendering.
- **Installed Runtimes & Tools (Verified)**:
  - Python `3.12.7` (`~/miniconda3/bin/python3`) — already includes `PyMuPDF 1.25.1` (`fitz.Page.insert_htmlbox`, `fitz.Page.find_tables`, `fitz.Story` verified present), `fastapi 0.115.6`, `uvicorn 0.34.0`, `pdfminer.six 20240706`, `pypdf 6.10.0`.
  - Node `v20.15.0` (`/usr/local/bin/node`) + `npm`, and Node `v22.22.2` hosting `codex`.
  - `codex` (`codex-cli 0.130.0`, `~/.nvm/versions/node/v22.22.2/bin/codex`):
    - Supports `codex mcp-server` (stdio MCP Server) and `codex exec --output-schema <FILE> --json --sandbox read-only --ephemeral -o <FILE>`.
  - `agy` (`1.5.25`, `~/.local/bin/agy`):
    - Note: `agy mcp` manages external MCP servers *consumed* by `agy` (there is NO `agy mcp-server` subcommand).
    - Instead, `agy` exposes `agy acp` (Agent Client Protocol stdio JSON-RPC server) and `agy -p --output-format json --json-schema <FILE> --disable-slash-commands`.
  - `claude` (`/opt/homebrew/bin/claude`): supports `-p --output-format json --json-schema <FILE>`.
  - TeX & PDF utilities: `/Library/TeX/texbin/xelatex`, `/opt/homebrew/bin/pdftoppm`, `/opt/homebrew/bin/pdftotext`.
- **Execution Isolation**: Create a dedicated project `.venv` (via `uv` or `python3 -m venv`) for project-specific packages (`mcp`, `aiosqlite`, `httpx`, `python-docx`, `openpyxl`, `latex2mathml`, `rapidocr-onnxruntime`, `pytest`, etc.) rather than polluting global conda state.

---

## 1. Architecture & Directory Structure

### Single-Command Local Architecture
- **No Docker, no Redis, no Celery, no external vector DB.**
- **Backend**: Python 3.12 + FastAPI + Uvicorn + `aiosqlite` (WAL mode) + `asyncio` task worker + SSE (`/api/jobs/{job_id}/events`).
- **Frontend**: React + TypeScript + Vite + Tailwind CSS + `pdfjs-dist` + `katex` + `react-markdown` + `remark-math` + `rehype-katex` + `lucide-react`.
- **Single-Port Serving**: Production `frontend/dist` is served directly by FastAPI on `http://127.0.0.1:8765` via `./start.sh` (Vite dev server proxies `/api` during development).

### Target Repository Layout
```text
paper-doc2x/
├── PLAN.md
├── pyproject.toml
├── start.sh                          # Launches backend (+ builds frontend if missing) at 127.0.0.1:8765
├── scripts/
│   └── probe_local_agents.py         # Phase 0 protocol probe for codex mcp-server & agy
├── data/                             # Gitignored runtime data (SQLite DB + per-doc extracted assets)
│   ├── app.db
│   └── docs/{doc_id}/
│       ├── source.pdf
│       ├── assets/                   # Cropped figure/table/formula PNGs
│       └── exports/
├── backend/
│   ├── app/
│   │   ├── main.py                   # FastAPI entrypoint, lifespan, static SPA mount
│   │   ├── config.py                 # Paths, 8GB memory caps, concurrency defaults, page limit (100)
│   │   ├── db/
│   │   │   ├── database.py           # aiosqlite WAL connection + schema initialization
│   │   │   └── models.py             # Pydantic models & DB repository helpers
│   │   ├── parser/
│   │   │   ├── pdf_pipeline.py       # Streaming 1..100 page parser + gc every 10 pages
│   │   │   ├── layout.py             # X-gutter multi-column detection, reading order, header/footer filter
│   │   │   ├── math_guard.py         # Display math & inline math detection + [[MATH_k]] placeholders
│   │   │   ├── table_figure.py       # fitz.Page.find_tables() + bitmap/vector drawing extraction
│   │   │   ├── merger.py             # Cross-column & cross-page incomplete sentence merging
│   │   │   └── ocr_optional.py       # Lazy RapidOCR (max 1 worker) & Vision API region crop OCR
│   │   ├── providers/
│   │   │   ├── base.py               # TranslatorProvider protocol & request/response contracts
│   │   │   ├── api_openai.py         # OpenAI-compatible (/v1/chat/completions: OpenAI/DeepSeek/Qwen/Ollama)
│   │   │   ├── api_anthropic.py      # Anthropic /v1/messages
│   │   │   ├── api_gemini.py         # Gemini REST generateContent
│   │   │   ├── mcp_client.py         # Generic MCP client (stdio / Streamable HTTP / SSE) + list_tools
│   │   │   ├── codex_adapter.py      # CodexMcpProvider (codex mcp-server) + CodexExecProvider fallback
│   │   │   ├── agy_adapter.py        # AgyPrintProvider (agy -p) + AgyAcpProvider (agy acp)
│   │   │   ├── claude_adapter.py     # Optional ClaudeCliProvider (claude -p)
│   │   │   └── cli_common.py         # Subprocess pool, session rotation, timeouts, read-only guardrails
│   │   ├── translator/
│   │   │   ├── glossary.py           # Pass 1: Abstract/heading/term pre-scan + editable glossary
│   │   │   ├── batcher.py            # Pass 2: Section-aware window batching + prev_context
│   │   │   ├── validator.py          # JSON ID alignment + strict [[MATH_k]] / [[CITE_k]] round-trip check
│   │   │   └── job_runner.py         # Async worker, TM cache, SSE broadcast, pause/resume/retry-failed
│   │   ├── exporters/
│   │   │   ├── pdf_layout.py         # Layout-preserving PDF via PyMuPDF insert_htmlbox + CJK font discovery
│   │   │   ├── pdf_bilingual.py      # Interleaved / Side-by-side 2-up / XeLaTeX clean reflowed PDF
│   │   │   ├── markdown_zip.py       # Markdown + images/ ZIP (bilingual or target-only)
│   │   │   ├── latex_zip.py          # Overleaf / xelatex-ready .tex + images/ ZIP
│   │   │   ├── docx_export.py        # python-docx with tables, figures, and OMML equations
│   │   │   └── xlsx_export.py        # openpyxl multi-sheet workbook (1 table = 1 worksheet)
│   │   ├── tools/
│   │   │   ├── qa_chat.py            # Paper AI companion (BM25/section retrieval + [p.X] jump citations)
│   │   │   └── pdf_toolbox.py        # Lightweight split / merge / page extract / outline viewer via fitz
│   │   └── api/
│   │       ├── routes_docs.py
│   │       ├── routes_jobs.py
│   │       ├── routes_providers.py
│   │       ├── routes_glossary.py
│   │       ├── routes_exports.py
│   │       └── routes_tools.py
│   └── tests/
├── bridges/
│   ├── agy_mcp_bridge.py             # Thin FastMCP stdio server wrapping agy (-p / acp) as MCP tools
│   └── local_doc_mcp.py              # Optional: expose Paper-Doc2X itself as an MCP server
└── frontend/
    ├── package.json
    ├── vite.config.ts
    └── src/
        ├── App.tsx
        ├── api/client.ts
        ├── pages/LibraryPage.tsx
        ├── pages/WorkbenchPage.tsx
        ├── pages/ToolboxPage.tsx
        ├── pages/SettingsPage.tsx
        └── components/
            ├── PdfPane.tsx           # Virtualized pdfjs-dist viewer + bbox overlay + region snip box
            ├── BilingualPane.tsx     # Synced EN/ZH cards, KaTeX, inline edit, single-block retranslate
            ├── OutlineSidebar.tsx    # TOC tree, figure/table index, status filters, dual search
            ├── GlossaryModal.tsx
            ├── ExportModal.tsx
            ├── PaperChatPane.tsx
            └── JobProgressBar.tsx
```

---

## 2. Core Data Model (SQLite WAL Schema)

Enable `PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON;` on startup.

```sql
CREATE TABLE documents (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    filename TEXT NOT NULL,
    file_hash TEXT NOT NULL,
    page_count INTEGER NOT NULL CHECK (page_count >= 1 AND page_count <= 100),
    source_lang TEXT NOT NULL DEFAULT 'en',
    target_lang TEXT NOT NULL DEFAULT 'zh-CN',
    parse_mode TEXT NOT NULL DEFAULT 'fast_native', -- fast_native | hybrid_ocr | vision_vlm
    status TEXT NOT NULL DEFAULT 'uploaded',        -- uploaded | parsing | parsed | parse_failed
    meta_json TEXT NOT NULL DEFAULT '{}',           -- {authors, abstract, domain, toc, paper_brief}
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE blocks (
    id TEXT PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    page_no INTEGER NOT NULL,
    order_idx INTEGER NOT NULL,
    col_idx INTEGER NOT NULL DEFAULT 0,
    bbox_json TEXT NOT NULL,                        -- [x0, y0, x1, y1] in PDF points
    block_type TEXT NOT NULL,                       -- title|heading|paragraph|display_math|table|figure|caption|footnote|reference|header_footer
    section_path TEXT NOT NULL DEFAULT '',
    source_text TEXT NOT NULL DEFAULT '',
    source_md TEXT NOT NULL DEFAULT '',
    placeholders_json TEXT NOT NULL DEFAULT '{}',   -- {"[[MATH_0]]": "$x^2$", "[[CITE_0]]": "[12]"}
    asset_path TEXT,                                -- relative path to cropped PNG if figure/table/display_math
    merge_group_id TEXT,                            -- links split sentences across columns/pages
    merge_part INTEGER DEFAULT 0,                   -- 0=first half, 1=second half
    status TEXT NOT NULL DEFAULT 'pending',         -- pending|translating|translated|failed|skipped|edited
    translated_md TEXT NOT NULL DEFAULT '',
    error_msg TEXT,
    provider_id TEXT,
    updated_at TEXT NOT NULL
);
CREATE INDEX idx_blocks_doc_page_order ON blocks(doc_id, page_no, order_idx);

CREATE TABLE glossary_terms (
    id TEXT PRIMARY KEY,
    doc_id TEXT REFERENCES documents(id) ON DELETE CASCADE, -- NULL = global glossary
    source_term TEXT NOT NULL,
    target_term TEXT NOT NULL,
    category TEXT DEFAULT 'general',
    locked INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE translation_memory (
    cache_key TEXT PRIMARY KEY,                     -- sha256(source_md + target_lang + style + glossary_hash)
    translated_md TEXT NOT NULL,
    provider_id TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE translation_jobs (
    id TEXT PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    page_start INTEGER NOT NULL,
    page_end INTEGER NOT NULL,
    provider_id TEXT NOT NULL,
    style_preset TEXT NOT NULL DEFAULT 'academic_fluent',
    skip_references INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'queued',          -- queued|running|paused|completed|failed|cancelled
    total_blocks INTEGER NOT NULL DEFAULT 0,
    completed_blocks INTEGER NOT NULL DEFAULT 0,
    failed_blocks INTEGER NOT NULL DEFAULT 0,
    current_page INTEGER NOT NULL DEFAULT 1,
    error_msg TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE provider_profiles (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,                             -- openai_compat|anthropic|gemini|codex_mcp|codex_exec|agy_print|agy_acp|claude_cli|generic_mcp
    config_json TEXT NOT NULL,
    concurrency_limit INTEGER NOT NULL DEFAULT 2,
    is_default INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
```

---

## 3. 100-Page Memory-Safe Academic PDF Parser Specification

### Key Requirements
1. **Hard Page Guard**: On upload, verify `fitz.open(path).page_count <= 100`. Reject `> 100` with clear `400` message (`"Maximum supported length is 100 pages"`).
2. **Streaming Page Loop**:
   - Iterate `page_no` from `1` to `page_count`. Never hold rendered pixmaps across pages.
   - Extract spans via `page.get_text("dict", flags=fitz.TEXTFLAGS_TEXT)`.
   - Every 10 pages, flush parsed `blocks` to SQLite and run `gc.collect()`.
3. **Header / Footer / Page-Number Filtering (`layout.py`)**:
   - Collect candidate blocks in top `< 8%` and bottom `> 92%` of page height across pages.
   - Normalized strings (digits stripped) recurring on `>= 3` pages (or `>= 30%` of pages for short docs) are tagged `header_footer` and marked `status = 'skipped'`.
4. **Multi-Column Reading Order (`layout.py`)**:
   - Partition page vertically into horizontal bands when wide blocks (`width > 0.65 * page_width`) span across columns (e.g., Title/Abstract, spanning Figures/Tables).
   - Within non-spanning bands, detect vertical whitespace gutters via X-interval projection (`1-col` vs `2-col` vs `3-col`).
   - Sort blocks top-to-bottom within column 0, then column 1, etc.
5. **Math & Citation Protection (`math_guard.py`)**:
   - **Display Math**: Identify blocks where math fonts (`CMMI`, `CMSY`, `CMEX`, `MSAM`, `MSBM`, `MTMI`, `STIX`, `CambriaMath`) exceed threshold OR block is centered with trailing equation number `(\d+(\.\d+)?)`. Store as `display_math`, crop `200 DPI` PNG to `assets/`, optionally convert to `$$...$$` via Vision OCR if enabled, and NEVER pass to prose translator.
   - **Inline Math & Citations**: Detect math-font spans, baseline-shifted sub/superscripts, isolated LaTeX-like equations, and numeric/author-year citations (`[1, 3-5]`, `(Vaswani et al., 2017)`). Replace each span with immutable placeholders `[[MATH_0]]`, `[[CITE_0]]`, storing raw originals in `placeholders_json`.
6. **Figures & Tables (`table_figure.py`)**:
   - Detect embedded raster images (`page.get_images(full=True)`) and clustered vector drawings (`page.get_drawings()`, merging nearby strokes within `12pt` whose combined area exceeds `40x40pt`) to capture TikZ/matplotlib figures. Crop at `180 DPI` to `assets/fig_p{p}_{i}.png`.
   - Extract tables with `page.find_tables()`. Store Markdown + structured 2D JSON representation in `source_md` (for DOCX/XLSX export) and crop fallback PNG if complex.
   - Bind adjacent `Figure N:` / `Table N:` blocks as `caption` (translated normally while keeping `Figure N` / `表 N` consistent).
7. **Cross-Column & Cross-Page Merging (`merger.py`)**:
   - Compare adjacent prose `paragraph` blocks `(prev, curr)` in reading order: if `prev` ends without terminal punctuation (`.`, `?`, `!`, `:`, `;`) and `curr` begins with lowercase or continuation word, assign a shared `merge_group_id`.
   - During translation, send `prev + " " + curr` as one logical sentence, then split the translated Chinese text back proportionally by source character lengths into `prev` (`merge_part=0`) and `curr` (`merge_part=1`) so layout-preserving PDF rendering fits both bounding boxes cleanly.
8. **Bibliography / References Detection**:
   - Detect top-level heading matching `^(?:\d+\.?\s*)?(references|bibliography|works cited)\b` (case-insensitive). Tag subsequent blocks up to next major `Appendix` heading as `reference`. When `skip_references=True` (default), mark them `skipped` cleanly.
9. **Optional On-Demand OCR (`ocr_optional.py`)**:
   - If a page has `< 20` extractable characters (`scanned` page) in `hybrid_ocr` mode, lazily load `rapidocr-onnxruntime` (single instance, 1 worker) page-by-page.
   - For user-drawn snip boxes in the UI, crop the exact PDF coordinates at `220 DPI` and route to configured Vision LLM API (or local `RapidOCR` fallback).

---

## 4. Translation Engine & MCP / AGY Adapter Specification

### 4.1 Unified Interface (`backend/app/providers/base.py`)
Every provider must implement:
- `healthcheck() -> ProviderHealth` (latency, model/tool availability, diagnostic message)
- `translate_batch(items: list[TranslateItem], context: BatchContext) -> list[TranslateOutput]`
- Optional: `vision_ocr(image_path: Path, mode: Literal["formula", "table", "text"]) -> str`
- Optional: `stream_chat(messages: list[dict], context: str) -> AsyncIterator[str]`

### 4.2 Standard API Providers
- **`OpenAICompatibleProvider`**: `httpx.AsyncClient` calling `{base_url}/chat/completions`. Supports API key, custom headers, `response_format={"type": "json_object"}` (with fallback prompt extraction if a local server like Ollama doesn't support `json_object`), configurable `concurrency` (default `4`), token-bucket rate limiter, exponential backoff on `429`/`5xx`.
- **`AnthropicProvider`**: `/v1/messages` (`x-api-key`, `anthropic-version`).
- **`GeminiProvider`**: Google AI REST `models/{model}:generateContent` with `responseMimeType: "application/json"`.

### 4.3 Codex, AGY & Generic MCP Providers (Crucial Implementation Rules)

> **Phase 0 First Rule**: Before writing `codex_adapter.py` or `agy_adapter.py`, run `scripts/probe_local_agents.py` against the actual local binaries (`codex mcp-server`, `codex exec`, `agy -p`, `agy acp`) and save their real `tools/list` / JSON-RPC schema into `backend/app/providers/PROTOCOL_NOTES.md`. Never guess undocumented field names.

1. **`CodexMcpProvider` (`backend/app/providers/codex_adapter.py`)**:
   - Uses official `mcp` Python SDK (`mcp.client.stdio.stdio_client` + `ClientSession`) to start:
     `~/.nvm/versions/node/v22.22.2/bin/codex mcp-server` (configurable binary path, auto-detecting `PATH` and `~/.nvm/versions/node/*/bin/codex`).
   - Calls `session.initialize()` and `session.list_tools()` to discover available tools (e.g., `codex`, `codex-reply`) and their exact `inputSchema`.
   - Passes read-only / no-tool constraints:
     - Configure `-c 'sandbox_mode="read-only"'` (or schema-verified `sandbox` argument).
     - System instruction in prompt: *"You are a pure academic translation engine. Do NOT execute shell commands, do NOT read or modify workspace files, do NOT browse files. Output ONLY valid JSON matching the requested schema."*
   - **Session Rotation for 100 Pages**: Keep a persistent stdio MCP session per worker, but start a **fresh conversation/thread every 10 batches** (or on top-level section change) so conversation history does not overflow on 1,000+ blocks.
   - **Current Codex transport (2026-12-06)**. OpenAI removed `codex mcp-server`. The installed legacy 0.130.0 binary passed discovery and timed out during generation. The local App Server probe completed a schema-validated translation with the bundled executable. Use the current `codex app-server --listen stdio://` as the maintained persistent path, and keep legacy `codex_mcp` selectable for installations where it works. [OpenAI migration guidance](https://developers.openai.com/codex/mcp-server)
   - **Fallback `CodexExecProvider`**: Stateless subprocess invoking:
     `codex exec --sandbox read-only --ephemeral --skip-git-repo-check --output-schema <tmp_schema.json> -o <tmp_out.json> -`

2. **`AgyProvider` (`backend/app/providers/agy_adapter.py`) + `bridges/agy_mcp_bridge.py`**:
   - **Direct `AgyPrintProvider`**: invokes `agy -p --output-format json --json-schema <schema_json> --disable-slash-commands --mode auto` with stdin prompt and timeout (`90s`).
   - **Direct `AgyAcpProvider`**: manages `agy acp` stdio JSON-RPC session pool (verified via Phase 0 probe).
   - **Unified MCP Bridge (`bridges/agy_mcp_bridge.py`)**: Implement a clean Python `FastMCP` stdio MCP Server exposing:
     - `translate_academic_batch(items_json: str, glossary_json: str, style: str, context_brief: str) -> str`
     - `paper_qa(question: str, excerpts_json: str) -> str`
     Internally delegates to `agy -p` / `agy acp`. Registering `python bridges/agy_mcp_bridge.py` as a preset in `GenericMcpProvider` lets users run `agy` natively through the exact same MCP pipeline UI as `codex mcp-server`!

3. **`GenericMcpProvider` (`backend/app/providers/mcp_client.py`)**:
   - Supports `stdio` (`command`, `args`, `env`), `streamable_http` (`url`, `headers`), and `sse`.
   - UI exposes **"Connect & Discover Tools"** button calling MCP `list_tools()`, allowing the user to pick any tool name and map input fields via simple template placeholders (`{{prompt}}`, `{{system_prompt}}`, `{{json_schema}}`).

4. **CLI/MCP Concurrency & Reliability Caps**:
   - Default `concurrency_limit = 1` (max `2`) for `codex_mcp`, `codex_exec`, `agy_*`, `claude_cli` to keep 8 GB RAM responsive.
   - Timeout `90s` per batch; on timeout or malformed JSON, automatically split batch in half (down to single block) and retry up to 2 times.

---

## 5. Two-Pass Translation Pipeline & Quality Safeguards

1. **Pass 1 — Global Pre-Analysis (`glossary.py`)**:
   - Extract Title + Abstract + all `heading` blocks + top frequent technical noun phrases.
   - Run 1 LLM call (optional toggle, skipped if user disables) to populate:
     - `meta_json.paper_brief`: ~150-word domain & method summary used as context for all batches.
     - Candidate `glossary_terms` (`source_term -> target_term`), saved as `locked=0` until user edits/locks them.
2. **Pass 2 — Sliding-Window Batching (`batcher.py`)**:
   - Pack adjacent translatable blocks within the same `section_path` up to token budget:
     - API providers: `~1,200` input tokens or max `8` blocks per batch.
     - MCP / CLI providers: `~750` input tokens or max `5` blocks per batch.
   - Include in every batch payload:
     - `paper_brief` + `section_path`
     - Only glossary entries whose `source_term` matches text in this batch (keeps prompt lean)
     - `prev_context`: last 1–2 sentences of the immediately preceding block (read-only reference, explicitly NOT in `items` to translate)
     - `items`: `[{"id": block_id, "type": block_type, "text": placeholder_protected_source}]`
   - Strict JSON output schema: `{"translations": [{"id": "...", "zh": "..."}]}`.
3. **Validator & Self-Healing (`validator.py`)**:
   - Check `set(returned_ids) == set(sent_ids)`.
   - Extract all `[[MATH_\d+]]` and `[[CITE_\d+]]` tokens from `source` and `zh`: counts and exact token names **must match 100%**.
   - If validation fails for specific block(s), re-queue only those individual blocks with explicit error feedback (`"Missing placeholder [[MATH_1]]"`) up to 2 retries; if still failing, mark `status='failed'` with `error_msg` so user can fix/retry in UI.
4. **Translation Memory (TM) & Partial Runs**:
   - Before dispatching any block, check `translation_memory` by `sha256(source_md + target_lang + style_preset + sorted_matched_glossary)`.
   - Support: **Translate Page Range** (e.g., `1..3` trial run), **Translate Full Paper (`1..100`)**, **Pause / Resume**, **Cancel**, **Retry Failed Only**.

---

## 6. Multi-Format Export Engine (`backend/app/exporters/`)

1. **Layout-Preserving Translated PDF (`pdf_layout.py`)**:
   - Open copy of `source.pdf`. Auto-discover macOS CJK fonts (`STSongti`, `Songti.ttc`, `PingFang`, `Hiragino Sans GB`, or bundled/configured Noto Serif SC fallback).
   - For each translated `paragraph` / `heading` / `title` / `caption` block (skipping `display_math`, `figure`, and `skipped` blocks):
     - Cover `bbox` with clean white rectangle (`page.draw_rect(..., fill=(1,1,1), color=None)`) — preserve underlying vector figures/equations outside text boxes.
     - Restore `[[MATH_k]]` / `[[CITE_k]]` tokens cleanly, convert inline `$...$` to readable Unicode/styled spans where feasible, and render using `page.insert_htmlbox(rect, html_fragment, css=...)` (auto-wraps CJK & scales down gently if text overflows `rect`).
2. **Bilingual PDFs (`pdf_bilingual.py`)**:
   - **Interleaved**: Original page `i` followed immediately by layout-preserved translated page `i`.
   - **Side-by-Side 2-Up**: Landscape page with Original page `i` on left half and Translated page `i` on right half (`show_pdf_page`).
   - **Reflowed Clean Academic PDF**: Generate bilingual `.tex` (`xeCJK` / `ctexart`) and compile with `/Library/TeX/texbin/xelatex` (with clean HTML/print-PDF fallback if TeX encounters exotic characters).
   - **Bilingual comparison preset (`pdf_xelatex`)**. Reflow to single-column A4 with English first and its Simplified Chinese translation directly below in a pale gray box. Pair titles, section headings, logical paragraphs, list items, and captions. Let long translation boxes flow across pages, preserve heading levels and numbering, and keep both language layers selectable. Retain each equation, figure, and table once, with paired captions and the original numbering. Keep bibliography entries in the source language when the translation job skips references. Name the downloaded file `<source stem>-双语对照.pdf`. The alternate page-interleaved and 2-up exports remain available.
   - **Reference inputs and outputs (2026-12-06)**. The supplied `2610.02865v1.pdf` is a 22-page US Letter arXiv PDF and its bilingual comparison is a 50-page A4 PDF. The supplied 76-page ICLR bilingual sample uses the same paragraph-pair presentation. `2609.36626v1.pdf` is a second arXiv input for local parse QA.

3. **Markdown + Images ZIP (`markdown_zip.py`)**:
   - Export `paper_zh.md` or `paper_bilingual.md` with `$...$` / `$$...$$`, Markdown tables, and `images/*.png`.
4. **LaTeX Source + Images ZIP (`latex_zip.py`)**:
   - Clean compilable `main.tex` (`\documentclass{article}` + `xeCJK` + `amsmath` + `graphicx` + `booktabs`) + `images/` folder ready for Overleaf or local `xelatex`.
5. **Word `.docx` (`docx_export.py`)**:
   - `python-docx` preserving headings, bilingual or target-only paragraphs, tables, embedded figures, and equations converted via `latex2mathml` → Office MathML (OMML) (with clean styled fallback if a specific LaTeX macro fails MathML conversion).
6. **Excel `.xlsx` (`xlsx_export.py`)**:
   - Export all parsed `table` blocks into one workbook (`Table_1_p3`, `Table_2_p7`, ...) with auto-fitted column widths.

---

## 7. API Endpoints & Frontend Capabilities

### Key Backend Routes
- `POST /api/docs/upload` — Validate PDF (`<= 100` pages), store file, start background parse job.
- `GET /api/docs`, `GET /api/docs/{id}`, `DELETE /api/docs/{id}`
- `GET /api/docs/{id}/pages/{page_no}` — Return blocks for page (plus PDF page dimensions); `GET /api/docs/{id}/pdf` — Range-request enabled PDF streaming for `pdf.js`.
- `PATCH /api/blocks/{block_id}` — Manual edit of `translated_md` or `status`.
- `POST /api/blocks/{block_id}/retranslate` — Single-block retranslate with optional custom instruction.
- `POST /api/docs/{id}/jobs` — Start translation (`page_start`, `page_end`, `provider_id`, `style_preset`, `skip_references`).
- `POST /api/jobs/{job_id}/pause|resume|cancel|retry-failed`
- `GET /api/jobs/{job_id}/events` — SSE stream (`progress`, `block_done`, `block_failed`, `job_done`).
- `GET/POST/PUT/DELETE /api/docs/{id}/glossary` + `POST /api/docs/{id}/glossary/extract` + import/export CSV/JSON.
- `GET/POST/PUT/DELETE /api/providers`, `POST /api/providers/{id}/test` (also discovers MCP tools for `generic_mcp` / `codex_mcp`).
- `POST /api/docs/{id}/export` (`format`: `pdf_layout | pdf_interleaved | pdf_sidebyside | pdf_xelatex | markdown_zip | latex_zip | docx | xlsx`).
- `POST /api/tools/snip-ocr` — Accepts `doc_id + page_no + normalized_bbox` OR uploaded image; returns `{latex, markdown, translated_md}`.
- `POST /api/tools/chat` — Streaming SSE Paper Q&A citing `[p.X]` block anchors.
- `POST /api/tools/pdf/split|merge|extract` — Lightweight `PyMuPDF` PDF utilities.

### Frontend UX Must-Haves
1. **Virtualized 100-Page PDF Canvas (`PdfPane.tsx`)**: Only render `pdf.js` `<canvas>` for visible pages `± 2` buffer pages; render SVG/HTML overlay rectangles for `blocks` on active pages; support **Snip Mode** (drag rectangle to recognize formula/table).
2. **Bidirectional Sync (`WorkbenchPage.tsx`)**: Clicking any PDF overlay box scrolls & highlights the corresponding bilingual block on the right (and vice versa).
3. **View Modes**: `EN + ZH Side/Stacked`, `ZH Only`, `Raw Markdown`. Live `KaTeX` preview + "Copy LaTeX" button per math block.
4. **Provider UI (`SettingsPage.tsx`)**: Preset templates for OpenAI/DeepSeek/Ollama, **Codex MCP (`codex mcp-server`)**, **Codex Exec**, **AGY (`agy -p` / `agy acp` / `agy_mcp_bridge`)**, and **Custom MCP Server** with 1-click "Probe Tools & Test Translation".

---

## 8. Phased Execution Plan & Acceptance Gates for Codex

### Phase 0: Project Scaffold & Local Agent Protocol Probe
- Initialize `paper-doc2x/` directory, Python `.venv`, `pyproject.toml`, `frontend/` Vite+React+TS scaffold, and `start.sh`.
- Write and run `scripts/probe_local_agents.py` against `codex mcp-server`, `codex exec`, `agy -p --output-format json --json-schema`, and `agy acp`; document exact schemas in `backend/app/providers/PROTOCOL_NOTES.md`.
- **Gate**: `pytest` runs cleanly; `npm run build` succeeds; `PROTOCOL_NOTES.md` records real verified CLI/MCP outputs.

### Phase 1: SQLite WAL Layer & 100-Page Streaming PDF Parser
- Implement `db/` schema & repositories and `parser/` (`pdf_pipeline.py`, `layout.py`, `math_guard.py`, `table_figure.py`, `merger.py`), plus upload/page APIs.
- **Gate**:
  - `pytest` covering multi-column reading order, header/footer removal, `[[MATH_k]]` extraction, cross-page merge, and `>100` page rejection.
  - Benchmark test generating a **100-page synthetic two-column academic PDF** (with equations, tables, and figures) and verifying full parse completes smoothly with RSS memory `< 600 MB`.

### Phase 2: Multi-Provider Adapters (API + Codex MCP + AGY + Generic MCP) & Job Runner
- Implement `providers/` (`api_*`, `mcp_client.py`, `codex_adapter.py`, `agy_adapter.py`, `bridges/agy_mcp_bridge.py`) and `translator/` (`glossary.py`, `batcher.py`, `validator.py`, `job_runner.py`).
- **Gate**:
  - `pytest` unit tests (mocked 429 retry, placeholder loss auto-repair, pause/resume checkpointing, TM hit).
  - Live integration smoke test: translate a 2-page test academic PDF through (a) mock/local OpenAI-compat API, (b) current Codex App Server (with `codex exec` fallback tested separately), and (c) `agy` / `agy_mcp_bridge`, confirming schema and `[[MATH_k]]` round-trip preservation. Record the legacy Codex MCP tool-discovery and live-generation results separately.

### Phase 3: Full Multi-Format Export Suite
- Implement all 6 exporters (`pdf_layout.py`, `pdf_bilingual.py`, `markdown_zip.py`, `latex_zip.py`, `docx_export.py`, `xlsx_export.py`).
- **Gate**: Export a sample parsed+translated paper to all formats; verify generated PDFs open with `PyMuPDF` and contain selectable CJK text, `.tex` compiles cleanly with `/Library/TeX/texbin/xelatex`, `.docx` opens with `python-docx`, `.xlsx` opens with `openpyxl`. Render and inspect the bilingual comparison's first page, a body page, and a figure or table page for paragraph pairing, gray translation boxes, selectable text, and asset placement.

### Phase 4: Frontend Workbench, Virtualized 100-Page Viewer & Settings UI
- Build `LibraryPage`, `WorkbenchPage` (`PdfPane`, `BilingualPane`, `OutlineSidebar`, `GlossaryModal`, `ExportModal`, `JobProgressBar`), and `SettingsPage`. Connect FastAPI static serving.
- **Gate**: `npm run build` succeeds; run Playwright headless E2E check against live `./start.sh` server verifying PDF upload -> parse -> bilingual scroll sync -> inline block edit -> export download, plus 100-page PDF scroll smoothness without browser memory spikes.

### Phase 5: Doc2X Extended Tools & Final Verification
- Implement `tools/qa_chat.py` (with `[p.X]` jump links), `ocr_optional.py` (snip OCR & screenshot formula-to-LaTeX), `tools/pdf_toolbox.py` (split/merge/extract), and optional `bridges/local_doc_mcp.py`.
- **Gate**: Full `pytest` suite passes; Playwright tests snip box & AI chat citation jump; verify fresh launch via `./start.sh` on `http://127.0.0.1:8765`.

---

## 9. Kickoff Command for Codex

```bash
cd /path/to/paper-doc2x
codex "Read PLAN.md carefully and execute Phase 0 through Phase 5 sequentially. Start with Phase 0: scaffold the project and run scripts/probe_local_agents.py to inspect the real schemas of codex mcp-server and agy before implementing the adapters. Verify every Phase gate with tests before advancing."
```
