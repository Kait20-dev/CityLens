-- User video uploads, GPU processing jobs and the processed video archive.
CREATE TABLE video_jobs (
    id TEXT PRIMARY KEY,
    origin TEXT NOT NULL CHECK (origin IN ('upload', 'import')),
    status TEXT NOT NULL CHECK (status IN ('queued', 'processing', 'completed', 'failed')),
    stage TEXT NOT NULL,
    progress REAL NOT NULL DEFAULT 0 CHECK (progress >= 0 AND progress <= 1),
    title TEXT NOT NULL,
    media_key TEXT NOT NULL,
    size_bytes INTEGER,
    probe TEXT NOT NULL DEFAULT '{}',
    duration_sec REAL,
    created_ms INTEGER NOT NULL,
    updated_ms INTEGER NOT NULL,
    started_ms INTEGER,
    finished_ms INTEGER,
    worker_id TEXT,
    lease_until_ms INTEGER,
    attempts INTEGER NOT NULL DEFAULT 0,
    reanalyze INTEGER NOT NULL DEFAULT 0 CHECK (reanalyze IN (0, 1)),
    error TEXT,
    layout TEXT,
    layout_source TEXT CHECK (layout_source IN ('auto', 'manual', 'import')),
    analysis TEXT,
    summary TEXT,
    series TEXT,
    provenance TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX video_jobs_queue ON video_jobs(status, created_ms);
CREATE INDEX video_jobs_recent ON video_jobs(created_ms DESC);

CREATE TABLE video_workers (
    id TEXT PRIMARY KEY,
    gpu_available INTEGER NOT NULL CHECK (gpu_available IN (0, 1)),
    gpu_name TEXT,
    engine TEXT,
    detail TEXT,
    last_seen_ms INTEGER NOT NULL
);
