#!/usr/bin/env python3
"""Process a video with a profile: tracks JSONL (contract format), counts, timings, optional demo video.

Timestamps come from the container (CAP_PROP_POS_MSEC), not from an assumed FPS.
Frames are sampled by *time* (--target-fps), which is what Adaptive FPS does in the engine.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import resource
import secrets
import sys
import time
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from citylens_vision.export import frame_record  # noqa: E402
from citylens_vision.pipeline import FrameProcessor, load_profile, load_scene  # noqa: E402
from citylens_vision.render import Renderer  # noqa: E402
from citylens_vision.types import CLASS_NAMES  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("video")
    ap.add_argument("--profile", required=True)
    ap.add_argument("--scene", help="scene JSON with zones/lines (normalised coordinates)")
    ap.add_argument("--models-dir", default=os.environ.get("CITYLENS_MODELS_DIR", "models"))
    ap.add_argument("--out", required=True, help="output directory (keep it outside the repository)")
    ap.add_argument("--start", type=float, default=0.0, help="seconds")
    ap.add_argument("--duration", type=float, default=None, help="seconds")
    ap.add_argument("--target-fps", type=float, default=None, help="sample frames by time; default: every frame")
    ap.add_argument("--crop", help="x,y,w,h in source pixels applied before everything (e.g. strip player UI)")
    ap.add_argument("--resize", help="W,H after crop")
    ap.add_argument("--render", action="store_true")
    ap.add_argument("--render-fps", type=float, default=None)
    ap.add_argument("--threads", type=int, default=None)
    ap.add_argument("--skip-duplicates", action="store_true", help="drop byte-identical consecutive frames (screen recordings)")
    args = ap.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    profile = load_profile(args.profile)
    cap = cv2.VideoCapture(args.video)
    if not cap.isOpened():
        print(f"cannot open {args.video}", file=sys.stderr)
        return 2
    src_w, src_h = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    crop = tuple(int(v) for v in args.crop.split(",")) if args.crop else (0, 0, src_w, src_h)
    W, H = (tuple(int(v) for v in args.resize.split(",")) if args.resize else (crop[2], crop[3]))
    scene = load_scene(args.scene, W, H)
    proc = FrameProcessor(profile, args.models_dir, W, H, scene, threads=args.threads)
    renderer = Renderer() if args.render else None
    writer = None
    prefix = f"s{secrets.token_hex(2)}-"  # session-scoped, random, carries no identity

    if args.start > 0:
        cap.set(cv2.CAP_PROP_POS_MSEC, args.start * 1000)
    end_t = None if args.duration is None else args.start + args.duration
    next_t = args.start
    prev_hash = None
    n_proc = 0
    pipe_times = []
    t_wall0 = time.perf_counter()
    with open(out / "tracks.jsonl", "w", encoding="utf-8") as fj, open(out / "events.csv", "w", encoding="utf-8") as fe:
        fe.write("line,track_id,class,direction,t_s\n")
        frame_idx = -1
        while True:
            t_read = time.perf_counter()
            ok, frame = cap.read()
            if not ok:
                break
            frame_idx += 1
            t_s = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000.0
            if end_t is not None and t_s > end_t:
                break
            if args.target_fps and t_s + 1e-6 < next_t:
                continue
            if args.skip_duplicates:
                h = hashlib.blake2b(frame[::8, ::8].tobytes(), digest_size=8).digest()
                if h == prev_hash:
                    continue
                prev_hash = h
            if args.target_fps:
                next_t = max(next_t + 1.0 / args.target_fps, t_s)
            x, y, w, h_ = crop
            frame = frame[y : y + h_, x : x + w]
            if (W, H) != (w, h_):
                frame = cv2.resize(frame, (W, H), interpolation=cv2.INTER_AREA)
            decode_s = time.perf_counter() - t_read
            dets, tracks, events = proc.step(frame, t_s)
            if dets is None and not renderer:
                proc.timer.add("decode", decode_s)
                pipe_times.append(time.perf_counter() - t_read)
                n_proc += 1
                continue
            for e in events:
                fe.write(f"{e[0]},{prefix}{e[1]},{CLASS_NAMES[e[2]]},{e[3]},{e[4]:.3f}\n")
            fj.write(json.dumps(frame_record(frame_idx, t_s, tracks, W, H, prefix), ensure_ascii=False) + "\n")
            if renderer:
                t_r = time.perf_counter()
                hdr = f"{profile['name']}  t={t_s:7.2f}s"
                vis = renderer.draw(frame, tracks, proc.zone_counters, proc.lines, hdr)
                if writer is None:
                    fps = args.render_fps or args.target_fps or cap.get(cv2.CAP_PROP_FPS) or 25
                    writer = cv2.VideoWriter(str(out / "render_raw.mp4"), cv2.VideoWriter_fourcc(*"mp4v"), fps, (W, H))
                writer.write(vis)
                proc.timer.add("render", time.perf_counter() - t_r)
            proc.timer.add("decode", decode_s)
            pipe_times.append(time.perf_counter() - t_read)
            n_proc += 1
    cap.release()
    if writer:
        writer.release()
    wall = time.perf_counter() - t_wall0

    summary = {
        "video": Path(args.video).name,
        "profile": profile["name"],
        "frames_processed": n_proc,
        "windows_per_frame": len(proc.windows),
        "frames_skipped_by_motion_gate": proc.skipped,
        "wall_s": round(wall, 2),
        "pipeline_fps": round(n_proc / wall, 3) if wall > 0 else None,
        "pipeline_ms": {
            "mean": float(np.mean(pipe_times) * 1e3) if pipe_times else None,
            "p95": float(np.percentile(pipe_times, 95) * 1e3) if pipe_times else None,
        },
        "stages": proc.timer.summary(),
        "peak_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1),
        "zones": {
            zc.zone.name: {CLASS_NAMES[c]: zc.total(c) for c in range(len(CLASS_NAMES)) if zc.total(c)}
            for zc in proc.zone_counters
        },
        "lines": {
            ln.name: {d: {CLASS_NAMES[c]: n for c, n in v.items()} for d, v in ln.counts.items()} for ln in proc.lines
        },
        "args": {k: v for k, v in vars(args).items() if k not in ("models_dir",)},
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({k: summary[k] for k in ("frames_processed", "pipeline_fps", "zones", "lines", "peak_rss_mb")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
