#!/usr/bin/env python3
"""Cut the region around a scene's zone out of a long video at a fixed sampling rate.

Long 15-minute recordings are decoded once; every detector/tracker experiment then reads
the small clip. The derived scene file is re-normalised to the clip so the same counting
code runs unchanged. Timestamps of the clip follow the source timeline (ffmpeg fps filter).

  prepare_roi_clips.py --video v7.mp4 --scene video7.json --fps 5 --out-dir roi/
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np


def region_for(scene: dict, W: int, H: int, margin_rel: float, min_margin: int) -> tuple[int, int, int, int]:
    pts = np.array([p for z in scene["zones"] for p in z["polygon"]] + [scene["lines"][0]["a"], scene["lines"][0]["b"]])
    pts = pts * [W, H]
    x0, y0 = pts.min(0)
    x1, y1 = pts.max(0)
    mx = max(min_margin, margin_rel * (x1 - x0))
    my = max(min_margin, margin_rel * (y1 - y0))
    # people standing on the far edge of the zone have their body above it: more margin on top
    x0, x1 = int(max(0, x0 - mx)), int(min(W, x1 + mx))
    y0, y1 = int(max(0, y0 - 1.5 * my)), int(min(H, y1 + my))
    # even sizes for the encoder
    return x0, y0, (x1 - x0) // 2 * 2, (y1 - y0) // 2 * 2


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--scene", required=True)
    ap.add_argument("--fps", type=float, default=5.0)
    ap.add_argument("--margin", type=float, default=0.6)
    ap.add_argument("--min-margin", type=int, default=80)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--rescene-only", action="store_true", help="keep the existing clip and crop, only re-derive the scene json")
    args = ap.parse_args()

    cap = cv2.VideoCapture(args.video)
    W, H = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    cap.release()
    scene = json.loads(Path(args.scene).read_text())
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    name = scene["name"]
    clip = out / f"{name}_roi.mp4"
    if args.rescene_only:
        x, y, w, h = json.loads((out / f"{name}_roi.json").read_text())["roi_clip"]["crop_xywh"]
    else:
        x, y, w, h = region_for(scene, W, H, args.margin, args.min_margin)
    cmd = [
        "ffmpeg", "-v", "error", "-y", "-i", args.video,
        "-vf", f"fps={args.fps},crop={w}:{h}:{x}:{y}",
        "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "12", str(clip),
    ]
    if not args.rescene_only:
        subprocess.run(cmd, check=True)

    def renorm(p):
        return [(p[0] * W - x) / w, (p[1] * H - y) / h]

    derived = dict(scene)
    derived["zones"] = [{"name": z["name"], "polygon": [renorm(p) for p in z["polygon"]]} for z in scene["zones"]]
    derived["lines"] = [dict(l, a=renorm(l["a"]), b=renorm(l["b"])) for l in scene["lines"]]
    derived["axis"] = {k: renorm(v) for k, v in scene.get("axis", {}).items()}
    derived["roi_clip"] = {"source_wh": [W, H], "crop_xywh": [x, y, w, h], "fps": args.fps}
    derived.pop("roi", None)
    (out / f"{name}_roi.json").write_text(json.dumps(derived, indent=1))
    print(f"{name}: crop {w}x{h}+{x}+{y} -> {clip}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
