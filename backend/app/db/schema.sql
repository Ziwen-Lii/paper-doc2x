CREATE TABLE IF NOT EXISTS documents (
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

CREATE TABLE IF NOT EXISTS blocks (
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
    table_json TEXT,
    caption_of TEXT,
    asset_path TEXT,                                -- relative path to cropped PNG if figure/table/display_math
    merge_group_id TEXT,                            -- links split sentences across columns/pages
    merge_part INTEGER DEFAULT 0,                   -- 0=first half, 1=second half
    status TEXT NOT NULL DEFAULT 'pending',         -- pending|translating|translated|failed|skipped|edited
    translated_md TEXT NOT NULL DEFAULT '',
    error_msg TEXT,
    provider_id TEXT,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_blocks_doc_page_order ON blocks(doc_id, page_no, order_idx);

CREATE TABLE IF NOT EXISTS glossary_terms (
    id TEXT PRIMARY KEY,
    doc_id TEXT REFERENCES documents(id) ON DELETE CASCADE, -- NULL = global glossary
    source_term TEXT NOT NULL,
    target_term TEXT NOT NULL,
    category TEXT DEFAULT 'general',
    locked INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS translation_memory (
    cache_key TEXT PRIMARY KEY,                     -- sha256(source_md + target_lang + style + glossary_hash)
    translated_md TEXT NOT NULL,
    provider_id TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS translation_jobs (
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

CREATE TABLE IF NOT EXISTS provider_profiles (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,                             -- openai_compat|anthropic|gemini|codex_mcp|codex_exec|agy_print|agy_acp|claude_cli|generic_mcp
    config_json TEXT NOT NULL,
    concurrency_limit INTEGER NOT NULL DEFAULT 2,
    is_default INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pages (
    doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    page_no INTEGER NOT NULL,
    width REAL NOT NULL,
    height REAL NOT NULL,
    rotation INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (doc_id, page_no)
);
