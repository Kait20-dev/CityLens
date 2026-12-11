CREATE TABLE video_jobs (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    created_ms INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('receiving', 'queued', 'processing', 'completed', 'failed')),
    lease TEXT,
    lease_until_ms INTEGER,
    result TEXT,
    error TEXT
);
CREATE INDEX video_jobs_queue ON video_jobs(status, created_ms);
