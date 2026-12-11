"""Engine trace + layout -> the analysis document the Backend turns into statistics.

People in a zone are counted per processed frame (tracked person ground points inside the
polygon) and aggregated per one-second sample as time mean and max. Crossings come from
the Engine's ControlLine (hysteresis, once per track and direction). The number of issued
track IDs is never used as a people count. Metric geometry is taken only from the
calibration module; without it area, width and density stay N/A.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

import cv2
import numpy as np

from citylens_vision.counting import ControlLine

SAMPLE_SEC = 1.0
HYSTERESIS_SHARE = 0.006  # of the frame diagonal
# Engine/LIVE status names -> Backend names; "unknown" carries no information.
VISIBILITY = {"blind": "offline", "unavailable": "offline", "unknown": None}


def _person_points(frame: dict, size: tuple[int, int]):
    w, h = size
    for track in frame.get("tracks", []):
        if track.get("class") != "person":
            continue
        x, y, bw, bh = (float(v) for v in track["bbox"])
        yield f"{frame.get('session', 's')}:{track['id']}", ((x + bw / 2) * w, (y + bh) * h)


def _key_id(key: str, ids: dict[str, int]) -> int:
    return ids.setdefault(key, len(ids) + 1)


def count_frames(frames: list[dict], layout: dict, size: tuple[int, int]):
    """Returns per-frame people per zone and the list of line crossings."""
    w, h = size
    scale = np.array([w - 1, h - 1], np.float32)
    polygons = {z["id"]: np.array(z["points"], np.float32) * scale for z in layout["zones"]}
    hysteresis = HYSTERESIS_SHARE * float(np.hypot(w, h))
    lines = {line["id"]: ControlLine(line["id"], tuple(np.array(line["a"]) * scale),
                                     tuple(np.array(line["b"]) * scale), hysteresis)
             for line in layout["lines"]}
    ids: dict[str, int] = {}
    per_frame, crossings = [], []
    for frame in frames:
        t = float(frame["time_s"])
        counts = dict.fromkeys(polygons, 0)
        for key, point in _person_points(frame, size):
            for zone_id, polygon in polygons.items():
                if cv2.pointPolygonTest(polygon, point, False) >= 0:
                    counts[zone_id] += 1
            tid = _key_id(key, ids)
            for line_id, line in lines.items():
                direction = line.update(tid, 0, point)
                if direction:
                    crossings.append({"t": round(t, 3), "line": line_id,
                                      "direction": direction, "class": "person"})
        status = (frame.get("visibility") or {}).get("status")
        per_frame.append((t, counts, VISIBILITY.get(status, status)))
    return per_frame, crossings


def samples(per_frame, duration: float, zone_ids: list[str]) -> list[dict]:
    """One sample per second of the video; seconds with no processed frame are not observed."""
    bins: dict[int, list] = {}
    for t, counts, status in per_frame:
        bins.setdefault(int(t // SAMPLE_SEC), []).append((counts, status))
    result = []
    for index in range(max(1, int(np.ceil(duration / SAMPLE_SEC)))):
        start = index * SAMPLE_SEC
        dt = round(min(SAMPLE_SEC, max(duration - start, 0.0)), 3) or SAMPLE_SEC
        rows = bins.get(index)
        if not rows:
            result.append({"t": round(start, 3), "dt": dt, "observed": False, "zones": {}})
            continue
        statuses = Counter(status for _, status in rows if status)
        zones = {z: {"mean": round(sum(c[z] for c, _ in rows) / len(rows), 3),
                     "max": max(c[z] for c, _ in rows)} for z in zone_ids}
        sample = {"t": round(start, 3), "dt": dt, "observed": True, "zones": zones}
        if statuses:
            sample["visibility"] = statuses.most_common(1)[0][0]
        result.append(sample)
    return result


def calibrate(zone: dict, video: Path, trace: Path, out: Path) -> dict:
    """Runs the calibration module for one zone; returns {} when it cannot measure."""
    target = out / f"calib-{zone['id']}"
    region = out / f"region-{zone['id']}.json"
    region.write_text(json.dumps({"outer": zone["points"], "holes": []}), encoding="utf-8")
    command = [sys.executable, "-m", "citylens_calib", "calibrate", "--frames", str(video),
               "--tracks", str(trace), "--region-json", str(region), "--camera-id", "archive",
               "--zone-id", zone["id"], "--space-type", "pedestrian_zone", "--out", str(target)]
    try:
        subprocess.run(command, capture_output=True, timeout=1800, check=True,
                       cwd=Path(__file__).resolve().parents[3] / "research" / "calibration")
        geometry = json.loads((target / "geometry.json").read_text(encoding="utf-8"))
    except (OSError, subprocess.SubprocessError, ValueError):
        return {"geometry_quality": "unavailable"}
    quality = geometry.get("data_quality") or "unavailable"
    if quality != "valid":
        return {"geometry_quality": quality}
    return {"geometry_quality": "valid", "area_m2": geometry.get("area_m2"),
            "length_m": geometry.get("length_m"), "width_m": geometry.get("width_m")}


def build(frames: list[dict], layout: dict, size: tuple[int, int], duration: float,
          geometry: dict[str, dict]) -> dict:
    per_frame, crossings = count_frames(frames, layout, size)
    zone_ids = [z["id"] for z in layout["zones"]]
    return {
        "duration_sec": round(duration, 3), "frame_width": size[0], "frame_height": size[1],
        "zones": [{"id": z["id"], "name": z.get("name"),
                   **geometry.get(z["id"], {"geometry_quality": "unavailable"})}
                  for z in layout["zones"]],
        "lines": [{"id": line["id"], "zone_id": line.get("zone_id")} for line in layout["lines"]],
        "samples": samples(per_frame, duration, zone_ids),
        "crossings": crossings,
    }
