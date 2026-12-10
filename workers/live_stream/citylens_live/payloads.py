"""Builders for CityLens contract payloads (contracts/schemas/*.schema.json).

Kept free of I/O so the tests validate every payload against the shared schemas.
No metric value (speed, area, density, width) is produced: the live camera has no
confirmed calibration, so those fields are null or absent.
"""

from __future__ import annotations

from .backend import utc_iso

QUALITY = {"healthy": "valid", "degraded": "degraded", "blind": "unavailable", "offline": "unavailable",
           "unknown": "degraded"}


def worker(worker_id: str, provider: str, inference_fps: float | None) -> dict:
    return {"worker_id": worker_id, "execution_provider": provider, "inference_fps": _fps(inference_fps)}


def camera(cfg: dict, worker_id: str, target_fps: float) -> dict:
    cam = cfg["camera"]
    return {
        "id": cam["id"],
        "name": cam["name"],
        # The public player page, never the signed media URL (public camera responses hide it anyway).
        "source": {"type": "http", "uri": cfg["source"]["address"]},
        "location": cam.get("location"),
        "enabled": True,
        "target_fps": float(target_fps),
        "adaptive_fps": False,
        "worker_id": worker_id,
    }


def zones(camera_id: str, scene: dict) -> list[dict]:
    out = []
    for z in scene.get("zones", []):
        out.append({"id": z["id"], "camera_id": camera_id, "name": z["name"], "type": "polygon",
                    "points": [{"x": float(x), "y": float(y)} for x, y in z["polygon"]], "enabled": True})
    for ln in scene.get("lines", []):
        out.append({"id": ln["id"], "camera_id": camera_id, "name": ln["name"], "type": "line",
                    "points": [{"x": float(ln["a"][0]), "y": float(ln["a"][1])},
                               {"x": float(ln["b"][0]), "y": float(ln["b"][1])}], "enabled": True})
    return out


def line_event(*, event_id: str, camera_id: str, worker_id: str, session_id: str, zone_id: str, epoch_s: float,
               source_time_ms: float, track_id: str, object_class: str, direction: str, confidence: float,
               visibility_status: str) -> dict:
    return {
        "event_id": event_id,
        "camera_id": camera_id,
        "worker_id": worker_id,
        "session_id": session_id,
        "zone_id": zone_id,
        "timestamp": utc_iso(epoch_s),
        "source_time_ms": round(max(source_time_ms, 0.0), 1),
        "type": "line_crossing",
        "track_id": track_id,
        "object_class": object_class,
        "direction": direction,
        "confidence": round(min(max(confidence, 0.0), 1.0), 4),
        "data_quality": QUALITY.get(visibility_status, "degraded"),
    }


def occupancy(*, camera_id: str, worker_id: str, zone_id: str, session_id: str, epoch_s: float,
              source_time_ms: float, observed_s: float, people_count: int | None, visibility: dict) -> dict:
    quality = QUALITY.get(visibility["status"], "degraded") if people_count is not None else "unavailable"
    if quality == "unavailable":  # Backend rule: unavailable <=> null count (no guessed zeros)
        people_count = None
    return {
        "camera_id": camera_id,
        "zone_id": zone_id,
        "worker_id": worker_id,
        "session_id": session_id,
        "timestamp": utc_iso(epoch_s),
        "source_time_ms": round(max(source_time_ms, 0.0), 1),
        "observed_duration_sec": round(min(max(observed_s, 0.001), 300.0), 3),
        "people_count": people_count,
        "data_quality": quality,
        "coverage": visibility.get("coverage"),
    }


def visibility(*, camera_id: str, worker_id: str, session_id: str, epoch_s: float, source_time_ms: float | None,
               vis: dict) -> dict:
    return {
        "camera_id": camera_id,
        "worker_id": worker_id,
        "session_id": session_id,
        "timestamp": utc_iso(epoch_s),
        "source_time_ms": None if source_time_ms is None else round(max(source_time_ms, 0.0), 1),
        "status": vis["status"],
        "coverage": vis["coverage"],
        "issues": list(vis["issues"]),
        "blind_zones": vis["blind_zones"],
    }


def telemetry(*, camera_id: str, worker_id: str, session_id: str, sequence: int, epoch_s: float,
              source_time_ms: float | None, source_fps: float | None, inference_fps: float | None,
              target_fps: float, latency_ms: float | None, dropped: int, processed: int,
              active_objects: dict, provider: str, vis: dict, res: dict) -> dict:
    ts = utc_iso(epoch_s)
    return {
        "schema_version": "1",
        "camera_id": camera_id,
        "worker_id": worker_id,
        "session_id": session_id,
        "sequence": sequence,
        "timestamp": ts,
        "source_time_ms": None if source_time_ms is None else round(max(source_time_ms, 0.0), 1),
        "source_fps": _fps(source_fps),
        "inference_fps": _fps(inference_fps),
        "target_inference_fps": float(target_fps),
        "processing_latency_ms": None if latency_ms is None else round(latency_ms, 1),
        "dropped_frames": int(dropped),
        "processed_frames": int(processed),
        "active_objects": {k: int(v) for k, v in active_objects.items()},
        "mode": "fixed",
        "execution_provider": provider,
        "cpu_percent": res.get("cpu_percent"),
        "ram_bytes": res.get("ram_bytes"),
        "gpu_percent": res.get("gpu_percent"),
        "visibility": {"camera_id": camera_id, "timestamp": ts, "status": vis["status"],
                       "coverage": vis["coverage"], "issues": list(vis["issues"]),
                       "blind_zones": vis["blind_zones"]},
    }


def _fps(v: float | None) -> float | None:
    return None if v is None else round(float(v), 2)
