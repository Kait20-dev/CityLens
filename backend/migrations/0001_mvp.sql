CREATE TABLE workers (
    id TEXT PRIMARY KEY NOT NULL,
    execution_provider TEXT NOT NULL,
    inference_fps REAL,
    last_seen_ms INTEGER NOT NULL
);

CREATE TABLE cameras (
    id TEXT PRIMARY KEY NOT NULL,
    worker_id TEXT REFERENCES workers(id),
    payload TEXT NOT NULL
);
CREATE INDEX cameras_worker ON cameras(worker_id);

CREATE TABLE zones (
    camera_id TEXT NOT NULL REFERENCES cameras(id) ON DELETE CASCADE,
    id TEXT NOT NULL,
    payload TEXT NOT NULL,
    configured INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (camera_id, id)
);

CREATE TABLE events (
    id TEXT PRIMARY KEY NOT NULL,
    camera_id TEXT NOT NULL,
    zone_id TEXT NOT NULL,
    timestamp_ms INTEGER NOT NULL,
    received_ms INTEGER NOT NULL,
    payload TEXT NOT NULL,
    FOREIGN KEY (camera_id, zone_id) REFERENCES zones(camera_id, id) ON DELETE CASCADE
);
CREATE INDEX events_camera_time ON events(camera_id, timestamp_ms);
CREATE INDEX events_zone_time ON events(camera_id, zone_id, timestamp_ms);

CREATE TABLE telemetry (
    camera_id TEXT NOT NULL REFERENCES cameras(id) ON DELETE CASCADE,
    session_id TEXT NOT NULL,
    sequence INTEGER NOT NULL,
    timestamp_ms INTEGER NOT NULL,
    received_ms INTEGER NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (camera_id, session_id, sequence)
);
CREATE INDEX telemetry_camera_time ON telemetry(camera_id, timestamp_ms DESC, received_ms DESC, sequence DESC);

CREATE TABLE visibility (
    id INTEGER PRIMARY KEY,
    camera_id TEXT NOT NULL REFERENCES cameras(id) ON DELETE CASCADE,
    timestamp_ms INTEGER NOT NULL,
    received_ms INTEGER NOT NULL,
    payload TEXT NOT NULL
);
CREATE INDEX visibility_camera_time ON visibility(camera_id, timestamp_ms DESC, received_ms DESC);

CREATE TABLE occupancy (
    camera_id TEXT NOT NULL,
    zone_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    timestamp_ms INTEGER NOT NULL,
    observed_from_ms INTEGER NOT NULL,
    received_ms INTEGER NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (camera_id, zone_id, session_id, timestamp_ms),
    FOREIGN KEY (camera_id, zone_id) REFERENCES zones(camera_id, id) ON DELETE CASCADE
);
CREATE INDEX occupancy_camera_time ON occupancy(camera_id, timestamp_ms);
CREATE INDEX occupancy_zone_time ON occupancy(camera_id, zone_id, timestamp_ms);

CREATE TABLE geometry (
    camera_id TEXT NOT NULL,
    zone_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    timestamp_ms INTEGER NOT NULL,
    received_ms INTEGER NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (camera_id, zone_id, version),
    FOREIGN KEY (camera_id, zone_id) REFERENCES zones(camera_id, id) ON DELETE CASCADE
);
CREATE INDEX geometry_zone_time ON geometry(camera_id, zone_id, timestamp_ms DESC, version DESC);
