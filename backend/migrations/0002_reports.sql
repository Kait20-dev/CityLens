CREATE TABLE report_districts (
    id TEXT PRIMARY KEY NOT NULL
);
CREATE TABLE report_district_cameras (
    district_id TEXT NOT NULL REFERENCES report_districts(id) ON DELETE CASCADE,
    camera_id TEXT NOT NULL REFERENCES cameras(id) ON DELETE CASCADE,
    PRIMARY KEY (district_id, camera_id)
);
CREATE TABLE reports (
    id TEXT PRIMARY KEY NOT NULL,
    created_ms INTEGER NOT NULL,
    updated_ms INTEGER NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('running', 'completed', 'failed')),
    body TEXT
);
CREATE INDEX reports_recent ON reports(created_ms DESC, id DESC);
