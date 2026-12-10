"""Validate camera imports and export separate front-end and Geometry payloads."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path

import cv2 as cv
from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from geometry import normalized
from inventory import write_json


def validators():
    schemas = (Path(__file__).resolve().parents[2] / "contracts" / "schemas").resolve()
    registry = Registry().with_resources(
        (path.as_uri(), Resource.from_contents(json.loads(path.read_text()))) for path in schemas.glob("*.json")
    )

    def validator(name, fragment=""):
        return Draft202012Validator({"$ref": (schemas / f"{name}.schema.json").as_uri() + fragment},
                                   registry=registry, format_checker=Draft202012Validator.FORMAT_CHECKER)
    return (validator("camera", "#/$defs/CameraCreate"),
            validator("camera", "#/$defs/PublicCamera"), validator("zone"), validator("geometry"))


def geometry_payload(record, result, folder, version):
    if not result["geometry"]:
        return None
    mask = cv.imread(str(folder/result["mask_file"]), cv.IMREAD_GRAYSCALE)
    if mask is None:
        raise ValueError(f"Geometry mask absent for camera {record['camera']['id']}")
    contours, _ = cv.findContours(mask, cv.RETR_EXTERNAL, cv.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    outline = max(contours, key=cv.contourArea)
    perimeter = cv.arcLength(outline, True)
    approximation = cv.approxPolyDP(outline, max(1.0, perimeter*.004), True)
    if len(approximation) < 3 or cv.contourArea(approximation) == 0:
        return None
    return {
        "camera_id": record["camera"]["id"], "zone_id": "control-roi",
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "space_type": record["space_type"], "polygon": normalized(approximation[:,0], mask.shape),
        **result["geometry"], "version": version, "confidence": None,
        "method": "adas_semantic_scope_with_provisional_calibration",
        "data_quality": "degraded",
        "counting_zone_ids": [z["id"] for z in record["zones"] if z["type"] == "line"],
    }


def export(folder, version):
    create_camera, public_camera, zone_schema, geometry_schema = validators()
    configs = json.loads((folder/"camera-import.json").read_text())["cameras"]
    geometry = {row["id"]: row for row in json.loads((folder/"geometry.json").read_text())}
    frontend, posts = [], []
    for record in configs:
        camera = record["camera"]
        create_camera.validate(camera)
        for zone in record["zones"]:
            zone_schema.validate(zone)
            if zone["camera_id"] != camera["id"]:
                raise ValueError("Zone camera_id mismatch")
        public = {**camera, "source": {"type": camera["source"]["type"]}, "status": "unknown", "worker_id": None}
        public_camera.validate(public)
        number = int(camera["id"].rsplit("-", 1)[1])
        payload = geometry_payload(record, geometry[number], folder, version)
        if payload:
            geometry_schema.validate(payload)
            posts.append(payload)
        frontend.append({"camera": public, "zones": record["zones"], "space_type": record["space_type"]})
    write_json(folder/"frontend-cameras.json", {"benchmark_only": True, "cameras": frontend})
    write_json(folder/"geometry-ingest.json", {"benchmark_only": True, "payloads": posts})
    print(f"Validated {len(configs)} camera imports and {len(posts)} Geometry payloads")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("survey_folder", type=Path)
    parser.add_argument("--version", type=int, default=1)
    args = parser.parse_args()
    export(args.survey_folder, args.version)


if __name__ == "__main__":
    main()
