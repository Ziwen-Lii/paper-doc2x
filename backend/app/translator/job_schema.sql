CREATE TABLE IF NOT EXISTS translation_job_options (
    job_id TEXT PRIMARY KEY REFERENCES translation_jobs(id) ON DELETE CASCADE,
    pre_analyze INTEGER NOT NULL,
    block_id TEXT,
    instruction TEXT NOT NULL DEFAULT '',
    model_override TEXT
);

CREATE TABLE IF NOT EXISTS translation_job_blocks (
    job_id TEXT NOT NULL REFERENCES translation_jobs(id) ON DELETE CASCADE,
    block_id TEXT NOT NULL REFERENCES blocks(id) ON DELETE CASCADE,
    baseline_updated_at TEXT NOT NULL,
    status TEXT NOT NULL,
    error_msg TEXT,
    PRIMARY KEY (job_id, block_id)
);

CREATE INDEX IF NOT EXISTS idx_translation_job_blocks_block ON translation_job_blocks(block_id);
CREATE INDEX IF NOT EXISTS idx_translation_jobs_doc_status ON translation_jobs(doc_id, status);
