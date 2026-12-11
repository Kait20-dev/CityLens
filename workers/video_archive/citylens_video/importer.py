"""Adds already processed videos to the unified archive without running inference.

Manifest (JSON list), one entry per record that may be shown to operators:
  {"media_key": "shibuya", "title": "Shibuya", "recorded_at": "2026-12-01T10:00:00Z",
   "trace": "/path/trace.jsonl[.gz]", "layout": {"zones": [...], "lines": [...]},
   "geometry": {"zone-1": {"geometry_quality": "valid", "area_m2": 120.0, ...}},
   "source": "organisers' scene 05"}
The processed video must already lie in <media root>/<media_key>/processed.mp4 (that is
where the stand serves it from behind operator auth). With a compatible trace and layout
the statistics are computed exactly as for uploads; without them the record is imported
with N/A statistics. Nothing is copied or published anywhere else.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

from . import analysis, inference, media
from .client import Backend

LOG = logging.getLogger("citylens_video.import")


def record(entry: dict, media_root: Path) -> dict:
    key = entry["media_key"]
    video = media_root / key / "processed.mp4"
    if not video.is_file():
        raise FileNotFoundError(f"{video} is missing")
    info = media.probe(video)
    body = {"title": entry.get("title") or key, "media_key": key, "duration_sec": round(info.duration, 3),
            "provenance": {"source": entry.get("source", "existing processed video"),
                           "inference": "not re-run (existing result)"}}
    if entry.get("recorded_at"):
        body["recorded_at"] = entry["recorded_at"]
    trace, layout = entry.get("trace"), entry.get("layout")
    if trace and layout:
        frames = inference.load_trace(Path(trace))
        size = (info.width, info.height)
        body["analysis"] = analysis.build(frames, layout, size, info.duration, entry.get("geometry", {}))
        body["layout"] = layout
    return body


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    p = argparse.ArgumentParser(prog="citylens_video.importer")
    p.add_argument("--manifest", type=Path, required=True)
    p.add_argument("--media-root", type=Path, default=Path(os.environ.get("CITYLENS_MEDIA_ROOT", "/var/lib/citylens/media")))
    p.add_argument("--backend", default=os.environ.get("CITYLENS_BACKEND_URL", "http://127.0.0.1:8080"))
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args(argv)
    token = os.environ.get("CITYLENS_SERVICE_TOKEN")
    if not token and not args.dry_run:
        raise SystemExit("CITYLENS_SERVICE_TOKEN is required")
    backend = Backend(args.backend, token or "-", "importer")
    failures = 0
    for entry in json.loads(args.manifest.read_text(encoding="utf-8-sig")):
        try:
            body = record(entry, args.media_root)
            if args.dry_run:
                LOG.info("%s: ok (statistics %s)", entry["media_key"], "yes" if "analysis" in body else "N/A")
                continue
            _, result = backend._json("POST", "/api/v1/videos/imports", body)  # noqa: SLF001
            LOG.info("%s: imported as %s", entry["media_key"], (result or {}).get("id"))
        except Exception as error:  # noqa: BLE001 - report and continue with the next record
            failures += 1
            LOG.error("%s: %s", entry.get("media_key"), error)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
