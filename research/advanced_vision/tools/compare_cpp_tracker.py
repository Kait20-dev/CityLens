#!/usr/bin/env python3
"""Parity check of the C++ ByteTrackDt port against the Python reference on a real
cached detection sequence (tools/detect_cache.py output).

Success = for every frame the same set of output boxes, with a consistent one-to-one
mapping between C++ and Python track ids over the whole sequence.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from citylens_vision.tracker import ByteTrackDt  # noqa: E402
from citylens_vision.types import Detections  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin", required=True)
    ap.add_argument("--cache", required=True)
    ap.add_argument("--max-frames", type=int, default=None)
    ap.add_argument("--min-score", type=float, default=0.1)
    args = ap.parse_args()

    c = np.load(args.cache)
    ts, fr, bx, sc, cl = c["t"], c["frame"], c["boxes"], c["scores"], c["classes"]
    n = len(ts) if args.max_frames is None else min(len(ts), args.max_frames)
    rows, py_out = [], defaultdict(dict)
    tracker = ByteTrackDt()
    for i in range(n):
        m = (fr == i) & (sc >= args.min_score)
        d = Detections(bx[m], sc[m], cl[m])
        for o in tracker.update(d, float(ts[i])):
            py_out[i][tuple(float(v) for v in o.box)] = o.tid
        t = float(ts[i])
        if m.any():
            rows += [f"{t!r},{b[0]!r},{b[1]!r},{b[2]!r},{b[3]!r},{s!r},{int(k)}" for b, s, k in zip(bx[m].tolist(), sc[m].tolist(), cl[m].tolist())]
        else:
            rows.append(f"{t!r},0,0,0,0,-1,0")
    with tempfile.NamedTemporaryFile("w", suffix=".csv") as f:
        f.write("\n".join(rows) + "\n")
        f.flush()
        res = subprocess.run([args.bin, f.name], capture_output=True, text=True, check=True)
    t_index = {float(v): i for i, v in enumerate(ts[:n].tolist())}
    cpp_out = defaultdict(dict)
    for line in res.stdout.splitlines():
        t, tid, _, x0, y0, x1, y1 = line.split(",")
        i = min(t_index, key=lambda v: abs(v - float(t)))
        cpp_out[t_index[i]][tuple(float(v) for v in (x0, y0, x1, y1))] = int(tid)

    mapping, frames_bad, outputs, box_mismatch, id_conflict = {}, 0, 0, 0, 0
    for i in range(n):
        a, b = list(py_out.get(i, {}).items()), list(cpp_out.get(i, {}).items())
        outputs += len(a)
        if len(a) != len(b):
            frames_bad += 1
            box_mismatch += 1
            continue
        used, bad = set(), False
        for box, pid in a:
            j = next((k for k, (cb, _) in enumerate(b) if k not in used and max(abs(x - y) for x, y in zip(box, cb)) <= 0.11), None)
            if j is None:
                bad = True
                box_mismatch += 1
                break
            used.add(j)
            if mapping.setdefault(pid, b[j][1]) != b[j][1]:
                bad = True
                id_conflict += 1
                break
        frames_bad += bad
    bijective = len(set(mapping.values())) == len(mapping)
    print(f"frames {n}, track outputs {outputs}, python ids {len(mapping)}, frames with mismatch {frames_bad} "
          f"(box sets {box_mismatch}, id conflicts {id_conflict}), id mapping bijective {bijective}")
    return 0 if frames_bad == 0 and bijective else 1


if __name__ == "__main__":
    sys.exit(main())
