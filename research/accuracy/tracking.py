"""Paired fixed-FPS runs with track continuity and manual line-event comparison."""

import argparse
from collections import defaultdict
import json
from pathlib import Path
import math
import os
from statistics import median
import subprocess


def audit_trace(frames):
    ids = defaultdict(list)
    events = []
    for number, frame in enumerate(frames):
        for track in frame["tracks"]:
            if track["class"] != "person":
                continue
            x, y, w, h = track["bbox"]
            ids[(frame["session"], track["id"])].append(
                (number, frame["time_s"], x + w / 2, y + h, h)
            )
        events.extend(x for x in frame["crossings"] if x["class"] == "person")
    returns = sum(
        n2 - n1 > 1
        for track in ids.values()
        for (n1, *_), (n2, *__) in zip(track, track[1:])
    )
    jitter = []
    for track in ids.values():
        for a, b, c in zip(track, track[1:], track[2:]):
            if c[0] - a[0] != 2 or not a[1] < b[1] < c[1]:
                continue
            fraction = (b[1] - a[1]) / (c[1] - a[1])
            predicted = (
                a[2] + fraction * (c[2] - a[2]),
                a[3] + fraction * (c[3] - a[3]),
            )
            jitter.append(math.hypot(b[2] - predicted[0], b[3] - predicted[1]) / b[4])
    return {
        "person_track_ids": len(ids),
        "singleton_ids": sum(len(chain) == 1 for chain in ids.values()),
        "reappearance_gaps_same_id": returns,
        "foot_interpolation_residual_median_bbox_heights": median(jitter)
        if jitter
        else None,
        "person_line_events": events,
    }


def event_match(events, truth, tolerance=0.55):
    remaining = set(range(len(truth)))
    matched = 0
    for event in sorted(events, key=lambda e: e["time_s"]):
        candidates = [
            (abs(event["time_s"] - truth[i]["time_s"]), i)
            for i in remaining
            if event["forward"] == truth[i]["forward"]
            and event["zone"] == truth[i]["zone"]
        ]
        best = min(candidates, default=None)
        if best and best[0] <= tolerance:
            remaining.remove(best[1])
            matched += 1
    return {
        "tp": matched,
        "fp": len(events) - matched,
        "fn": len(remaining),
        "tolerance_s": tolerance,
    }


def run(args, data, config, name, model):
    folder = (args.output / name).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    trace = folder / "tracks.jsonl"
    engine_config = {
        "detector": {
            "model": str(model.resolve()),
            "device": args.device,
            "fallback_cpu": False,
            "confidence": 0.25,
            "threads": 2,
        },
        "worker": {"id": "accuracy-offline"},
        "cameras": [{**config, "trace_output": str(trace)}],
    }
    config_path = folder / "engine.local.json"
    if not args.reuse:
        if trace.exists():
            raise ValueError(
                f"{trace} exists; choose a fresh output directory or --reuse"
            )
        config_path.write_text(json.dumps(engine_config, indent=2) + "\n")
        result = subprocess.run(
            [args.engine, str(config_path)],
            capture_output=True,
            text=True,
            timeout=args.timeout,
            env={**os.environ, "CITYLENS_BACKEND_URL": ""},
        )
        (folder / "engine.log").write_text(result.stderr)
        (folder / "stdout.json").write_text(result.stdout)
        if result.returncode:
            return {"status": "failed", "engine_code": result.returncode}
    elif json.loads(config_path.read_text()) != engine_config:
        raise ValueError("Saved configuration differs from requested run")
    summary = json.loads((folder / "stdout.json").read_text())
    frames = [json.loads(line) for line in trace.read_text().splitlines()]
    result = {"status": "processed", "engine": summary, **audit_trace(frames)}
    if "manual_events" in data:
        start, end = data.get("manual_review_seconds", [0, float("inf")])
        observed = [
            event
            for event in result["person_line_events"]
            if start <= event["time_s"] < end
        ]
        result["event_accuracy"] = event_match(observed, data["manual_events"])
        result["events_outside_review"] = len(result["person_line_events"]) - len(
            observed
        )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--engine", required=True)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--device", default="cpu", choices=["cpu", "cuda"])
    parser.add_argument("--reuse", action="store_true")
    parser.add_argument("--timeout", type=int, default=1800)
    args = parser.parse_args()
    records = json.loads(args.plan.read_text())
    args.output.mkdir(parents=True, exist_ok=True)
    all_results = []
    for data in records:
        for combination in data["runs"]:
            name = f"scene-{data['scene']:02}-{combination['name']}"
            config = {**data["config"], **combination["config"]}
            out = run(args, data, config, name, args.model)
            all_results.append(
                {
                    "scene": data["scene"],
                    "run": name,
                    "split": data["split"],
                    "target_fps": config["target_fps"],
                    "inference_view": config["inference_view"],
                    **out,
                }
            )
            (args.output / "tracking.json").write_text(
                json.dumps(all_results, indent=2, allow_nan=False) + "\n"
            )
            print(
                name, out["status"], len(out.get("person_line_events", [])), flush=True
            )


if __name__ == "__main__":
    main()
