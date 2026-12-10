"""Inspect query plans against an isolated synthetic SQLite database."""

import json
import sqlite3
from pathlib import Path

output = Path("dataset.local/integration-final")
output.mkdir(parents=True, exist_ok=True)
db = sqlite3.connect(":memory:")
db.executescript(Path("backend/migrations/0001_mvp.sql").read_text())
queries = {
    "camera_list": (
        "SELECT cameras.payload,workers.last_seen_ms FROM cameras LEFT JOIN workers ON workers.id=cameras.worker_id ORDER BY cameras.id",
        (),
    ),
    "zone_list": (
        "SELECT payload FROM zones WHERE camera_id=? AND configured=1",
        ("synthetic",),
    ),
    "geometry": (
        "SELECT payload FROM geometry WHERE camera_id=? AND zone_id=? AND timestamp_ms<? ORDER BY timestamp_ms DESC,version DESC LIMIT 1",
        ("synthetic", "roi", 2000),
    ),
    "occupancy": (
        "SELECT timestamp_ms,observed_from_ms,payload FROM occupancy WHERE camera_id=? AND zone_id=? AND timestamp_ms>? AND timestamp_ms<=? AND observed_from_ms<? ORDER BY timestamp_ms,received_ms,session_id",
        ("synthetic", "roi", 0, 2000, 2000),
    ),
    "events": (
        "SELECT timestamp_ms,payload FROM events WHERE camera_id=? AND timestamp_ms>=? AND timestamp_ms<?",
        ("synthetic", 0, 2000),
    ),
    "telemetry": (
        "SELECT payload,received_ms FROM telemetry WHERE camera_id=? ORDER BY timestamp_ms DESC,received_ms DESC,sequence DESC LIMIT 1",
        ("synthetic",),
    ),
}
plans = {
    name: [row[3] for row in db.execute("EXPLAIN QUERY PLAN " + sql, args)]
    for name, (sql, args) in queries.items()
}
(output / "query-plans.json").write_text(json.dumps(plans, indent=2))
print(json.dumps(plans, indent=2))
