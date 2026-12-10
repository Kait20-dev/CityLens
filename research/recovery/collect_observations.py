"""Bounded CPU collection on separated windows; never combine IDs across windows."""

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

import cv2 as cv

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "research/calibration"), str(ROOT / "research/accuracy")]
from citylens_calib.observations import (
    filter_people,
    filter_vehicles,
    load_tracks_jsonl,
)
from tracking import audit_trace


def sample_clip(source, output, start, duration, fps):
    cap = cv.VideoCapture(str(source))
    source_fps = cap.get(cv.CAP_PROP_FPS)
    width, height = (
        int(cap.get(cv.CAP_PROP_FRAME_WIDTH)),
        int(cap.get(cv.CAP_PROP_FRAME_HEIGHT)),
    )
    cap.set(cv.CAP_PROP_POS_MSEC, start * 1000)
    writer = cv.VideoWriter(
        str(output), cv.VideoWriter_fourcc(*"MJPG"), fps, (width, height)
    )
    if not cap.isOpened() or not writer.isOpened() or source_fps <= 0:
        raise ValueError("Cannot decode source or create observation clip")
    times = []
    next_time = start
    try:
        while len(times) < round(duration * fps) and cap.grab():
            clock = cap.get(cv.CAP_PROP_POS_MSEC) / 1000
            if clock + 0.5 / source_fps < next_time:
                continue
            ok, frame = cap.retrieve()
            if not ok:
                break
            writer.write(frame)
            times.append(clock)
            next_time = start + len(times) / fps
    finally:
        cap.release()
        writer.release()
    if len(times) != round(duration * fps):
        raise ValueError(f"Incomplete window: {len(times)} samples")
    return {
        "image_size": [width, height],
        "source_fps": source_fps,
        "sample_fps": fps,
        "source_times_s": times,
        "encoding": "MJPG; sampled frames, not original-rate tracking benchmark",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scene", type=int)
    parser.add_argument("--start", type=float, action="append", required=True)
    parser.add_argument("--seconds", type=int, default=60)
    parser.add_argument("--fps", type=float, default=3)
    parser.add_argument("--engine", required=True)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--input-size", type=int, default=640)
    parser.add_argument("--view", choices=["full", "roi"], default="full")
    parser.add_argument("--budget-seconds", type=int, default=900)
    args = parser.parse_args()
    deadline = time.monotonic() + args.budget_seconds
    manifest = json.loads((ROOT / "dataset.local/manifest.json").read_text())
    scene = next(s for s in manifest["scenes"] if s["id"] == args.scene)
    zone_config = json.loads(
        (ROOT / "dataset.local/accuracy/debug-plan.json").read_text()
    )[args.scene - 1]["config"]
    base = ROOT / f"dataset.local/calibration-data-recovery/scene-{args.scene:02}"
    base.mkdir(parents=True, exist_ok=True)
    for start in args.start:
        folder = base / f"{int(start):04}s-{args.seconds}s-{args.view}"
        folder.mkdir(exist_ok=True)
        if (folder / "summary.json").exists():
            saved = json.loads((folder / "engine.local.json").read_text())
            sampling = json.loads((folder / "sampling.json").read_text())
            if (
                saved["detector"]["model"] != str(args.model.resolve())
                or saved["detector"]["input_width"] != args.input_size
                or sampling["sample_fps"] != args.fps
            ):
                raise ValueError(
                    "Completed window has different model/sampling settings"
                )
            print(folder.name, "reused completed window", flush=True)
            continue
        if time.monotonic() + 30 >= deadline:
            print("Collection budget exhausted; previous windows retained", flush=True)
            break
        begin = time.monotonic()
        clip = folder / "sampled.avi"
        metadata_path = folder / "sampling.json"
        if not metadata_path.exists():
            metadata = sample_clip(
                Path(manifest["root"]) / scene["video"],
                clip,
                start,
                args.seconds,
                args.fps,
            )
            metadata_path.write_text(json.dumps(metadata, indent=2))
        else:
            metadata = json.loads(metadata_path.read_text())
        config = {
            "worker": {"id": "calibration-collection"},
            "detector": {
                "model": str(args.model.resolve()),
                "device": "cpu",
                "fallback_cpu": False,
                "input_width": args.input_size,
                "input_height": args.input_size,
                "threads": 2,
                "confidence": 0.25,
            },
            "cameras": [
                {
                    "id": scene["camera_id"],
                    "source": {"type": "file", "uri": str(clip)},
                    "target_fps": args.fps + 0.1,
                    "adaptive_fps": False,
                    "realtime": False,
                    "inference_view": args.view,
                    "zones": zone_config["zones"],
                    "analyze_visibility": False,
                    "allow_unknown_visibility": True,
                    "lost_seconds": 0.8,
                    "new_track_confidence": 0.4,
                    "trace_output": str(folder / "tracks.jsonl"),
                    "debug_output": "",
                }
            ],
        }
        path = folder / "engine.local.json"
        path.write_text(json.dumps(config, indent=2))
        trace = folder / "tracks.jsonl"
        if trace.exists():
            trace.rename(folder / f"tracks.partial.{time.time_ns()}.jsonl")
        with (
            (folder / "stdout.json").open("w") as stdout,
            (folder / "engine.log").open("w") as stderr,
        ):
            process = subprocess.Popen(
                [args.engine, str(path)],
                stdout=stdout,
                stderr=stderr,
                env={**os.environ, "CITYLENS_BACKEND_URL": ""},
                start_new_session=True,
            )
            try:
                code = process.wait(timeout=max(1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
                (folder / "incomplete.json").write_text(
                    json.dumps({"reason": "wall_budget_exhausted"})
                )
                raise
        if code:
            raise RuntimeError(f"Engine failed ({code}); inspect local log")
        frames = [
            json.loads(line)
            for line in (folder / "tracks.jsonl").read_text().splitlines()
        ]
        boxes = load_tracks_jsonl(folder / "tracks.jsonl", metadata["image_size"])
        summary = {
            "scene": args.scene,
            "start_s": start,
            "duration_s": args.seconds,
            "view": args.view,
            "sample_fps": args.fps,
            "wall_seconds": time.monotonic() - begin,
            "tracking_accuracy": "not_measured; collection-only",
            **audit_trace(frames),
        }
        summary.pop("person_line_events")
        for kind, selected in (
            ("person", filter_people(boxes, metadata["image_size"])),
            ("car", filter_vehicles(boxes, metadata["image_size"])),
        ):
            counts = Counter(b.track for b in selected)
            summary[kind + "_candidate_tracklets"] = sum(
                v >= 4 for v in counts.values()
            )
        summary["independence"] = (
            "candidate tracklets only; do not pool windows or views"
        )
        (folder / "summary.json").write_text(json.dumps(summary, indent=2))
        print(json.dumps(summary), flush=True)


if __name__ == "__main__":
    main()
