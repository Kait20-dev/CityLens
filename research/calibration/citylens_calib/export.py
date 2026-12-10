"""Export to the CityLens Geometry contract and to a full calibration report."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import math
from pathlib import Path

import numpy as np

SCHEMA = Path(__file__).resolve().parents[3] / "contracts" / "schemas" / "geometry.schema.json"


def _plain(value):
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items() if not str(k).startswith("_")}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, np.ndarray):
        return _plain(value.tolist())
    if isinstance(value, (np.floating, float)):
        return float(value) if math.isfinite(float(value)) else None
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, np.bool_):
        return bool(value)
    return value


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(_plain(data), ensure_ascii=False, indent=2), encoding="utf-8")


def normalised_polygon(polygon_px: np.ndarray, image_size: tuple[int, int]) -> list[dict]:
    limits = np.array(image_size, float) - 1
    points = np.clip(np.asarray(polygon_px, float) / limits, 0, 1)
    return [{"x": float(x), "y": float(y)} for x, y in points]


def geometry_contract(report: dict, *, camera_id: str, zone_id: str, space_type: str,
                      polygon_px: np.ndarray, image_size: tuple[int, int], version: int = 1,
                      timestamp: str | None = None, worker_id: str | None = None) -> dict:
    """Geometry object (contracts/schemas/geometry.schema.json). Null dimensions on abstention."""
    status = report.get("status", "unavailable")
    available = status in {"valid", "degraded"}
    dims = report.get("dimensions", {})
    uncertainty = None
    if available and dims.get("area_m2"):
        value = dims["area_m2"]
        low, high = report["ranges"]["area_m2"]
        uncertainty = {"relative_min": float(min(1.0, max(0.0, (value - low) / value))),
                       "relative_max": float(min(1.0, max(0.0, (high - value) / value)))}
    geometry = {
        "camera_id": camera_id,
        "zone_id": zone_id,
        "timestamp": timestamp or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "space_type": space_type,
        "polygon": normalised_polygon(polygon_px, image_size),
        "length_m": float(dims["length_m"]) if available else None,
        "width_m": float(dims["width_m"]) if available else None,
        "area_m2": float(dims["area_m2"]) if available else None,
        "method": f"metric_calibration/{report.get('method') or 'none'}",
        "version": int(version),
        "data_quality": status if status in {"valid", "degraded"} else "unavailable",
        "confidence": float(report["confidence"]) if available else None,
        "uncertainty": uncertainty,
    }
    if worker_id:
        geometry["worker_id"] = worker_id
    return geometry


def validate_geometry(geometry: dict, schema_path: Path = SCHEMA) -> list[str]:
    """Return validation errors; empty list if valid or if jsonschema/schema is unavailable."""
    try:
        import jsonschema
    except ImportError:
        return ["jsonschema_not_installed_validation_skipped"]
    if not schema_path.exists():
        return [f"schema_not_found:{schema_path.name}"]
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    validator = jsonschema.Draft202012Validator(schema)
    return [e.message for e in validator.iter_errors(geometry)]
