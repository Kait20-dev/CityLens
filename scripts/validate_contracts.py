"""Проверка OpenAPI, схем и согласованности синтетического набора."""

import json
from pathlib import Path

from jsonschema import Draft202012Validator
from openapi_spec_validator import validate
from openapi_spec_validator.readers import read_from_filename
from referencing import Registry, Resource

CONTRACTS = Path(__file__).resolve().parents[1] / "contracts"


def validate_contracts():
    schema_paths = sorted((CONTRACTS / "schemas").glob("*.schema.json"))
    examples = CONTRACTS / "examples"
    schema_names = {path.name.removesuffix(".schema.json") for path in schema_paths}
    example_names = {
        path.stem.removeprefix("synthetic-")
        for path in examples.glob("synthetic-*.json")
    }
    if not schema_names or schema_names != example_names:
        raise ValueError(f"Schema/example names differ: {schema_names ^ example_names}")

    schemas = {path: json.loads(path.read_text(encoding="utf-8")) for path in schema_paths}
    registry = Registry().with_resources(
        (path.as_uri(), Resource.from_contents(schema))
        for path, schema in schemas.items()
    )
    samples = {}
    for path, schema in schemas.items():
        name = path.name.removesuffix(".schema.json")
        example_path = examples / f"synthetic-{name}.json"
        sample = json.loads(example_path.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
        Draft202012Validator(
            {"$ref": path.as_uri()}, registry=registry,
            format_checker=Draft202012Validator.FORMAT_CHECKER,
        ).validate(sample)
        samples[name] = sample
        print(f"OK {example_path.name}")

    camera_id = samples["camera"]["id"]
    for name in ("zone", "event", "visibility", "telemetry", "statistics"):
        if samples[name]["camera_id"] != camera_id:
            raise ValueError(f"Inconsistent camera_id: {name}")

    event = samples["event"]
    track = samples["tracked_object"]
    telemetry = samples["telemetry"]
    stats = samples["statistics"]
    if (
        event["zone_id"] != samples["zone"]["id"]
        or stats["zone_id"] != samples["zone"]["id"]
        or event["session_id"] != telemetry["session_id"]
        or event["track_id"] != track["track_id"]
        or event["object_class"] != track["class"]
        or telemetry["visibility"] != samples["visibility"]
    ):
        raise ValueError("Inconsistent synthetic example links")

    geometry = samples["geometry"]
    occupancy = samples["occupancy"]
    if (
        geometry["camera_id"] != camera_id
        or occupancy["camera_id"] != camera_id
        or geometry["zone_id"] != occupancy["zone_id"]
        or geometry["worker_id"] != samples["worker"]["worker_id"]
        or occupancy["worker_id"] != samples["worker"]["worker_id"]
        or occupancy["session_id"] != event["session_id"]
        or samples["zone"]["id"] not in geometry["counting_zone_ids"]
    ):
        raise ValueError("Inconsistent synthetic MVP example links")

    spec, base_uri = read_from_filename(str(CONTRACTS / "openapi.yaml"))
    validate(spec, base_uri=base_uri)
    print("OK openapi.yaml and synthetic example links")


if __name__ == "__main__":
    validate_contracts()
