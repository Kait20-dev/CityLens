"""Detection + ByteTrackDt tracking over the whole video, written as an Engine trace.

`native` runs the existing C++ Engine (CUDA, ByteTrackDt, OpenCV visibility) exactly as
`workers/live_stream/render_native_extreme.py` does, but on the full frame of any
resolution. `python` runs the same ByteTrackDt pipeline from research/advanced_vision with
ONNX Runtime CUDA for nodes where the native binary is not built. Both write one JSON line
per processed frame: {session, frame, time_s, tracks:[{id,class,score,bbox:[x,y,w,h]}],
visibility:{status}} with coordinates normalised to 0..1.
"""

from __future__ import annotations

import json
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable

from .media import VideoInfo

Progress = Callable[[float], None]
FULL_FRAME = [{"x": 0, "y": 0}, {"x": 1, "y": 0}, {"x": 1, "y": 1}, {"x": 0, "y": 1}]


def _count_lines(path: Path) -> int:
    try:
        with path.open("rb") as handle:
            return sum(chunk.count(b"\n") for chunk in iter(lambda: handle.read(1 << 20), b""))
    except OSError:
        return 0


def run_native(binary: Path, model: Path, video: Path, info: VideoInfo, out: Path,
               target_fps: float, progress: Progress) -> dict:
    trace = out / "trace.jsonl"
    config = out / "engine.json"
    config.write_text(json.dumps({
        "worker": {"id": "archive-worker"},
        "detector": {"model": str(model.resolve()), "adapter": "advanced", "device": "cuda",
                     "input_width": 640, "input_height": 640,
                     "tile_size": 640, "tile_overlap": .35, "confidence": .08, "nms_iou": .5},
        "cameras": [{"id": "archive", "source": {"type": "file", "uri": str(video.resolve())},
                     "tracker": "bytetrack_dt", "target_fps": target_fps, "adaptive": False,
                     "new_track_confidence": .18, "lost_seconds": 3, "inference_view": "tile",
                     "analyze_visibility": True,
                     "zones": [{"id": "frame", "type": "polygon", "points": FULL_FRAME}],
                     "trace_output": str(trace.resolve())}],
    }), encoding="utf-8")
    expected = max(1.0, info.duration * min(target_fps, info.fps))
    process = subprocess.Popen([str(binary.resolve()), str(config)], stderr=subprocess.PIPE,
                               text=True)
    stderr: list[str] = []
    reader = threading.Thread(target=lambda: stderr.extend(process.stderr), daemon=True)
    reader.start()
    while process.poll() is None:
        progress(min(0.99, _count_lines(trace) / expected))
        time.sleep(5)
    reader.join(timeout=5)
    if process.returncode != 0:
        tail = "".join(stderr[-5:]).strip()[-300:]
        raise RuntimeError(f"Engine exited with {process.returncode}: {tail}")
    return {"engine": "citylens_vision (C++)", "device": "cuda", "tracker": "bytetrack_dt",
            "model": model.name, "target_fps": target_fps}


def run_python(profile_path: Path, models_dir: Path, video: Path, info: VideoInfo, out: Path,
               target_fps: float, progress: Progress) -> dict:
    import cv2  # noqa: PLC0415 - heavy imports only on the python engine path
    from citylens_live.gpu import executed_provider, prepare  # noqa: PLC0415
    from citylens_live.visibility import LiveVisibility  # noqa: PLC0415
    from citylens_vision.pipeline import FrameProcessor, load_profile  # noqa: PLC0415
    from citylens_vision.types import CLASS_NAMES  # noqa: PLC0415

    profile = load_profile(profile_path)
    if profile["detector"].get("device") != "cuda":
        raise ValueError("The archive worker requires a CUDA profile")
    prepare("cuda", out)
    capture = cv2.VideoCapture(str(video))
    if not capture.isOpened():
        raise RuntimeError("Cannot open the normalised video")
    width, height = info.width, info.height
    processor = FrameProcessor(profile, models_dir, width, height,
                               {"zones": [], "lines": [], "roi": None})
    provider = None  # proven after the first inference (ONNX Runtime node profile)
    visibility = LiveVisibility([])
    step = 1.0 / target_fps
    next_t, index = 0.0, -1
    with (out / "trace.jsonl").open("w", encoding="utf-8") as trace:
        try:
            while True:
                ok, frame = capture.read()
                if not ok:
                    break
                index += 1
                t = capture.get(cv2.CAP_PROP_POS_MSEC) / 1000.0
                if t + 1e-6 < next_t:
                    continue
                next_t += step * max(1, int((t - next_t) / step) + 1)
                _, tracks, _ = processor.step(frame, t)
                if provider is None:
                    provider = executed_provider(processor.detector, "cuda")
                status = visibility.assess(frame, t)["status"]
                trace.write(json.dumps({
                    "session": "archive", "frame": index, "time_s": round(t, 4),
                    "tracks": [{"id": tr.tid, "class": CLASS_NAMES[tr.cls],
                                "score": round(float(tr.score), 4),
                                "bbox": [round(float(tr.box[0]) / width, 6),
                                         round(float(tr.box[1]) / height, 6),
                                         round(float(tr.box[2] - tr.box[0]) / width, 6),
                                         round(float(tr.box[3] - tr.box[1]) / height, 6)]}
                               for tr in tracks],
                    "visibility": {"status": status},
                }) + "\n")
                if index % 50 == 0:
                    progress(min(0.99, t / max(info.duration, 1e-3)))
        finally:
            capture.release()
    return {"engine": "citylens_vision (Python ByteTrackDt)", "device": provider,
            "tracker": "bytetrack_dt", "model": profile["detector"]["file"],
            "target_fps": target_fps}


def load_trace(path: Path) -> list[dict]:
    """Reads a trace (plain or gzip) into frames sorted by time."""
    import gzip  # noqa: PLC0415

    opener = gzip.open if path.suffix == ".gz" else open
    frames = []
    with opener(path, "rt", encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                frames.append(json.loads(line))
    frames.sort(key=lambda f: float(f.get("time_s", 0)))
    return frames
