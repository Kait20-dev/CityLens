"""Summary of a worker run from its --metrics JSONL (telemetry, events, occupancy records).

    python workers/live_stream/tools/summarize_run.py dataset.local/live-stream/run.jsonl
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from datetime import datetime

import numpy as np


def ts(s: str) -> float:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def pct(values, q):
    v = [x for x in values if x is not None]
    return round(float(np.percentile(v, q)), 2) if v else None


def main(path: str) -> None:
    recs = [json.loads(l) for l in open(path, encoding="utf-8") if l.strip()]
    tel = [r for r in recs if r["kind"] == "telemetry"]
    live = [r for r in tel if r.get("inference_fps") is not None]
    ev = [r for r in recs if r["kind"] == "event"]
    occ = [r for r in recs if r["kind"] == "occupancy"]
    t0, t1 = ts(tel[0]["timestamp"]), ts(tel[-1]["timestamp"])
    res = [r["resources"] for r in tel if r.get("resources")]
    gaps = [ts(b["timestamp"]) - ts(a["timestamp"]) for a, b in zip(tel, tel[1:])]
    out = {
        "duration_s": round(t1 - t0, 1),
        "telemetry_records": len(tel),
        "max_telemetry_gap_s": round(max(gaps), 2) if gaps else None,
        "source_fps_p50": pct([r["source_fps"] for r in live], 50),
        "inference_fps": {"p5": pct([r["inference_fps"] for r in live], 5),
                          "p50": pct([r["inference_fps"] for r in live], 50),
                          "mean_from_counters": round((tel[-1]["processed_frames"] - live[0]["processed_frames"]) /
                                                      max(t1 - ts(live[0]["timestamp"]), 1e-6), 2)},
        "processing_latency_ms": {"p50": pct([r["processing_latency_ms"] for r in live], 50),
                                  "p95": pct([r["processing_latency_ms"] for r in live], 95)},
        "decoded_frames": tel[-1]["decoded"], "processed_frames": tel[-1]["processed_frames"],
        "dropped_stale_frames": tel[-1]["dropped_frames"],
        "dropped_share": round(tel[-1]["dropped_frames"] / max(tel[-1]["decoded"], 1), 4),
        "reconnects": tel[-1]["reconnects"],
        "disconnected_telemetry_records": sum(1 for r in tel if not r.get("connected")),
        "sessions": len({r["session_id"] for r in tel}),
        "hls_frames": tel[-1]["hls_frames"], "hls_restarts": tel[-1]["hls_restarts"],
        "cpu_percent_all_cores": {"p50": pct([r["cpu_percent"] for r in res], 50),
                                  "max": pct([r["cpu_percent"] for r in res], 100)},
        "system_cpu_percent_p50": pct([r.get("system_cpu_percent") for r in res], 50),
        "ram_mb": {"p50": pct([r["ram_bytes"] / 2**20 for r in res], 50),
                   "max": pct([r["ram_bytes"] / 2**20 for r in res], 100)},
        "gpu_percent": {"p50": pct([r["gpu_percent"] for r in res], 50),
                        "max": pct([r["gpu_percent"] for r in res], 100)},
        "vram_used_mb": {"p50": pct([(r["vram_used_bytes"] or 0) / 2**20 for r in res], 50),
                         "max": pct([(r["vram_used_bytes"] or 0) / 2**20 for r in res], 100)},
        "backend": tel[-1].get("backend"),
        "events": dict(Counter(f"{e['zone_id']}:{e['object_class']}:{e['direction']}" for e in ev)),
        "occupancy_records": len(occ),
        "people_in_zones_max": {z: max((o["people_count"] or 0) for o in occ if o["zone_id"] == z)
                                for z in sorted({o["zone_id"] for o in occ})},
        "visibility_status": dict(Counter(r["visibility"]["status"] for r in tel)),
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main(sys.argv[1])
