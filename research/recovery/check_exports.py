"""Validate local release artifacts against an isolated real Backend (synthetic occupancy)."""

import argparse
import hashlib
import json
import math
import os
import secrets
import socket
import subprocess
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import cv2 as cv
import numpy as np
from area import projected_area

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("backend", type=Path)
parser.add_argument("artifacts", type=Path)
args = parser.parse_args()
with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
token = secrets.token_urlsafe(32)
with tempfile.TemporaryDirectory(prefix="citylens-recovery-") as temp:
    env = {
        **os.environ,
        "CITYLENS_MODE": "LOCAL",
        "CITYLENS_BIND": f"127.0.0.1:{port}",
        "CITYLENS_SERVICE_TOKEN": token,
        "CITYLENS_DATABASE_URL": f"sqlite://{temp}/test.sqlite",
    }
    proc = subprocess.Popen(
        [str(args.backend.resolve())], env=env, stdout=subprocess.DEVNULL
    )

    def call(path, method="GET", value=None):
        request = Request(
            f"http://127.0.0.1:{port}{path}",
            method=method,
            data=json.dumps(value).encode() if value is not None else None,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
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
        call(
            "/api/v1/workers",
            "POST",
            {
                "worker_id": "recovery",
                "execution_provider": "CPU",
                "inference_fps": None,
            },
        )
        checked = 0
        for path in sorted(
            args.artifacts.glob("scene-*/reference/backend-geometry.local.json")
        ):
            geometry = json.loads(path.read_text())
            camera, zone = geometry["camera_id"], geometry["zone_id"]
            config = json.loads(
                (path.parent / "camera-geometry.local.json").read_text()
            )
            assert config["id"] == camera and config["zone_id"] == zone
            assert config["counting_zone_ids"] == geometry["counting_zone_ids"]
            if geometry["area_m2"] is not None:
                maskpath = Path(config["occupancy_mask"])
                assert (
                    hashlib.sha256(maskpath.read_bytes()).hexdigest()
                    == config["mask_sha256"]
                )
                mask = cv.imread(str(maskpath), cv.IMREAD_GRAYSCALE)
                h, w = mask.shape
                pixel_h = np.array(config["image_to_ground"]).reshape(3, 3) @ np.diag(
                    [1 / (w - 1), 1 / (h - 1), 1]
                )
                assert math.isclose(
                    projected_area(mask > 127, pixel_h),
                    geometry["area_m2"],
                    rel_tol=1e-8,
                )
            else:
                assert "image_to_ground" not in config

            call(
                "/api/v1/cameras",
                "POST",
                {
                    "id": camera,
                    "name": camera,
                    "enabled": True,
                    "target_fps": 5,
                    "adaptive_fps": False,
                    "worker_id": "recovery",
                    "location": None,
                    "source": {"type": "file", "uri": "synthetic-registration.mp4"},
                },
            )
            zones = [
                {
                    "id": zone,
                    "camera_id": camera,
                    "name": zone,
                    "enabled": True,
                    "type": "polygon",
                    "points": geometry["polygon"],
                }
            ]
            for line in geometry.get("counting_zone_ids", []):
                zones.append(
                    {
                        "id": line,
                        "camera_id": camera,
                        "name": line,
                        "enabled": True,
                        "type": "line",
                        "points": [{"x": 0.2, "y": 0.1}, {"x": 0.2, "y": 0.9}],
                    }
                )
            call(f"/api/v1/cameras/{camera}/zones", "PUT", zones)
            geometry["worker_id"] = "recovery"
            start = datetime.now(UTC).replace(microsecond=0)
            stamp = lambda dt: dt.isoformat().replace("+00:00", "Z")
            geometry["timestamp"] = stamp(start)
            call("/api/v1/ingest/geometry", "POST", geometry)
            call(
                "/api/v1/ingest/occupancy",
                "POST",
                {
                    "camera_id": camera,
                    "zone_id": zone,
                    "worker_id": "recovery",
                    "session_id": "synthetic-recovery",
                    "timestamp": stamp(start + timedelta(seconds=30)),
                    "source_time_ms": 30000,
                    "observed_duration_sec": 30,
                    "people_count": 8,
                    "data_quality": "valid",
                    "coverage": 1,
                },
            )
            query = urlencode(
                {
                    "interval_start": stamp(start),
                    "interval_end": stamp(start + timedelta(seconds=60)),
                }
            )
            result = call(f"/api/v1/cameras/{camera}/zones/{zone}/analytics?{query}")
            if geometry["area_m2"] is None:
                assert result["density_per_m2"] is None
            else:
                assert math.isclose(
                    result["density_per_m2"], 8 / geometry["area_m2"], rel_tol=1e-8
                ), result
            assert result["observed_duration_sec"] == 30, result
            checked += 1
        assert checked > 0, "No release artifacts found"
        print(
            f"Validated {checked} release payloads; synthetic occupancy: N/S, null and 30s observation"
        )
    finally:
        proc.terminate()
        proc.wait(timeout=10)
