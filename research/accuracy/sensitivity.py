"""Check the real Backend formulas with synthetic independent perturbations."""

import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
import time
from urllib.request import Request, urlopen


def token_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return secrets.token_urlsafe(24), sock.getsockname()[1]


def verify(call, key, area, width, people, count):
    cid = f"synthetic-{key}"
    polygon = [
        {"x": 0.1, "y": 0.1},
        {"x": 0.9, "y": 0.1},
        {"x": 0.9, "y": 0.9},
        {"x": 0.1, "y": 0.9},
    ]
    call(
        "/api/v1/cameras",
        "POST",
        {
            "id": cid,
            "name": cid,
            "source": {"type": "file", "uri": "synthetic.mp4"},
            "location": None,
            "enabled": True,
            "target_fps": 5,
            "adaptive_fps": False,
        },
    )
    call(
        f"/api/v1/cameras/{cid}/zones",
        "PUT",
        [
            {
                "id": "roi",
                "camera_id": cid,
                "name": "roi",
                "type": "polygon",
                "points": polygon,
                "enabled": True,
            },
            {
                "id": "line",
                "camera_id": cid,
                "name": "line",
                "type": "line",
                "points": polygon[:2],
                "enabled": True,
            },
        ],
    )
    call(
        "/api/v1/ingest/geometry",
        "POST",
        {
            "camera_id": cid,
            "zone_id": "roi",
            "timestamp": "2026-01-01T10:00:00Z",
            "space_type": "sidewalk",
            "polygon": polygon,
            "length_m": None,
            "width_m": width,
            "area_m2": area,
            "method": "synthetic_sensitivity",
            "version": 1,
            "data_quality": "valid",
            "confidence": None,
            "counting_zone_ids": ["line"],
        },
    )
    call(
        "/api/v1/ingest/occupancy",
        "POST",
        {
            "camera_id": cid,
            "zone_id": "roi",
            "session_id": "fixture",
            "timestamp": "2026-01-01T10:01:00Z",
            "source_time_ms": 60000,
            "observed_duration_sec": 60,
            "people_count": people,
            "data_quality": "valid",
            "coverage": 1,
        },
    )
    for i in range(count):
        clock = datetime(
            2026, 1, 1, 10, 0, 20, microsecond=i * 10000, tzinfo=timezone.utc
        )
        call(
            "/api/v1/ingest/events",
            "POST",
            {
                "camera_id": cid,
                "event_id": f"{cid}-{i}",
                "zone_id": "line",
                "timestamp": clock.isoformat().replace("+00:00", "Z"),
                "source_time_ms": 20000 + i * 10,
                "session_id": "fixture",
                "track_id": f"synthetic-{i}",
                "type": "line_crossing",
                "object_class": "person",
                "direction": "forward",
                "confidence": 1,
                "data_quality": "valid",
            },
        )
    result = call(
        f"/api/v1/cameras/{cid}/zones/roi/analytics?"
        "interval_start=2026-01-01T10:00:00Z&interval_end=2026-01-01T10:02:00Z"
    )
    density = people / area if area else None
    specific = count / width if width else None
    expected_score = (
        1 + math.floor(9 * min(1, 0.6 * density / 2 + 0.4 * specific / 20) + 0.5)
        if area and width
        else None
    )
    for field, want in {
        "density_per_m2": density,
        "flow_per_min": count,
        "flow_per_min_per_m": specific,
        "occupancy_score": expected_score,
    }.items():
        observed = result[field]
        if (want is None and observed is not None) or (
            want is not None and (observed is None or not math.isclose(observed, want))
        ):
            raise AssertionError(f"{key}: {field}: expected {want}, got {observed}")
    return {
        "scenario": key,
        "synthetic": True,
        "area_m2": area,
        "width_m": width,
        "people": people,
        "crossings": count,
        **result,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backend", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    token, port = token_port()
    scenarios = [
        ("nominal", 20, 2, 20, 20),
        ("area-small", 16, 2, 20, 20),
        ("area-large", 24, 2, 20, 20),
        ("width-small", 20, 1.6, 20, 20),
        ("width-large", 20, 2.4, 20, 20),
        ("occupancy-low", 20, 2, 16, 20),
        ("occupancy-high", 20, 2, 24, 20),
        ("crossings-low", 20, 2, 20, 16),
        ("crossings-high", 20, 2, 20, 24),
        ("combined-low", 24, 2.4, 16, 16),
        ("combined-high", 16, 1.6, 24, 24),
        ("area-unknown", None, 2, 20, 20),
        ("width-unknown", 20, None, 20, 20),
    ]
    with tempfile.TemporaryDirectory(prefix="citylens-sensitivity-") as work:
        env = {
            **os.environ,
            "CITYLENS_MODE": "LOCAL",
            "CITYLENS_SERVICE_TOKEN": token,
            "CITYLENS_BIND": f"127.0.0.1:{port}",
            "CITYLENS_DATABASE_URL": f"sqlite://{work}/test.sqlite",
            "CITYLENS_DENSITY_WEIGHT": "0.6",
            "CITYLENS_FLOW_WEIGHT": "0.4",
            "CITYLENS_DENSITY_REFERENCE": "2",
            "CITYLENS_FLOW_REFERENCE": "20",
        }
        proc = subprocess.Popen([str(args.backend.resolve())], env=env)

        def call(path, method="GET", value=None):
            data = json.dumps(value).encode() if value is not None else None
            request = Request(
                f"http://127.0.0.1:{port}" + path,
                data=data,
                method=method,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {token}",
                },
            )
            with urlopen(request, timeout=5) as response:
                body = response.read()
                return json.loads(body) if body else None

        try:
            for attempt in range(50):
                try:
                    call("/health")
                    break
                except OSError:
                    if attempt == 49:
                        raise
                    time.sleep(0.1)
            rows = [verify(call, *scenario) for scenario in scenarios]
        finally:
            proc.terminate()
            proc.wait(timeout=10)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(rows, indent=2, allow_nan=False) + "\n")
    print(f"Verified {len(rows)} synthetic scenarios against running Backend")


if __name__ == "__main__":
    main()
