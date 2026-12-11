"""Archive worker loop: heartbeat -> claim -> process -> upload -> complete.

The Backend hands out at most one processing job at a time and only to a worker whose
last heartbeat reported a usable GPU. The heartbeat thread keeps running while a job is
processed, which also extends the job lease; a worker that dies loses the lease and the
job returns to the queue.
"""

from __future__ import annotations

import argparse
import gzip
import logging
import os
import shutil
import socket
import tempfile
import threading
import time
from pathlib import Path

from . import REPO, analysis, inference, layout, media, render
from .client import Backend, LeaseLost

LOG = logging.getLogger("citylens_video")
STAGES = {"download": (0.0, 0.05), "normalize": (0.05, 0.1), "inference": (0.1, 0.7),
          "layout": (0.7, 0.75), "calibration": (0.75, 0.8), "render": (0.8, 0.95),
          "upload": (0.95, 0.99)}


class Permanent(Exception):
    """The input cannot be processed; retrying will not help."""


class Heartbeat(threading.Thread):
    def __init__(self, backend: Backend, engine: str, min_free_mib: int, interval: float):
        super().__init__(daemon=True)
        self.backend, self.engine = backend, engine
        self.min_free_mib, self.interval = min_free_mib, interval
        self.busy = threading.Event()
        self.stop = threading.Event()
        self.gpu: dict = {"available": False}

    def beat(self) -> None:
        # While our own job runs, the VRAM it uses must not mark the GPU unavailable.
        gpu = media.probe_gpu(0 if self.busy.is_set() else self.min_free_mib)
        self.gpu = gpu
        try:
            self.backend.heartbeat(gpu, self.engine)
        except Exception as error:  # noqa: BLE001 - the loop retries on the next beat
            LOG.warning("heartbeat failed: %s", error)

    def run(self) -> None:
        while not self.stop.wait(self.interval):
            self.beat()


class Job:
    def __init__(self, args, backend: Backend, claim: dict):
        self.args, self.backend, self.claim = args, backend, claim
        self.id = claim["job_id"]
        self._last = 0.0

    def stage(self, name: str, fraction: float = 0.0) -> None:
        low, high = STAGES[name]
        now = time.monotonic()
        if fraction and now - self._last < 3:
            return
        self._last = now
        self.backend.progress(self.id, name, low + (high - low) * fraction)

    def run(self, work: Path) -> None:
        self.stage("download")
        source = work / "source.media"
        self.backend.download(self.claim["files"]["source"], source)
        self.stage("normalize")
        video = work / "normalized.mp4"
        try:
            media.normalize(source, video, self.args.max_side)
            info = media.probe(video)
        except Exception as error:  # noqa: BLE001
            raise Permanent(f"Видео не удалось декодировать: {type(error).__name__}") from error
        trace_path, provenance = self.trace(work, video, info)
        frames = inference.load_trace(trace_path)
        size = (info.width, info.height)
        self.stage("layout")
        manual = self.claim.get("layout")
        plan = manual if manual and manual.get("zones") else layout.auto_layout(
            frames, video, self.args.mapillary_model, info.duration, size, work)
        self.stage("calibration")
        geometry = {zone["id"]: analysis.calibrate(zone, video, trace_path, work)
                    for zone in plan["zones"]}
        document = analysis.build(frames, plan, size, info.duration, geometry)
        self.stage("render")
        processed, preview = work / "processed.mp4", work / "preview.jpg"
        render.render(video, info, frames, plan, processed, preview, self.args.nvenc,
                      lambda f: self.stage("render", f))
        media.verify_playable(processed)
        self.stage("upload")
        mask = work / "mask.png"
        import cv2  # noqa: PLC0415
        combined = sum(layout.zone_mask(z["points"], size) // 255 for z in plan["zones"]) > 0
        cv2.imwrite(str(mask), combined.astype("uint8") * 255)
        for name, path in (("processed.mp4", processed), ("preview.jpg", preview),
                           ("trace.jsonl.gz", trace_path), ("mask.png", mask)):
            self.backend.upload(self.id, name, path)
        provenance.update({"resolution": f"{info.width}x{info.height}", "fps": round(info.fps, 3),
                           "layout": "manual" if manual else "auto",
                           "zone_methods": sorted({z.get("method", "manual") for z in plan["zones"]}),
                           "worker": self.backend.worker_id})
        self.backend.complete(self.id, document, plan, provenance)

    def trace(self, work: Path, video: Path, info: media.VideoInfo):
        stored = self.claim["files"].get("trace")
        if self.claim.get("reanalyze") and stored:
            path = work / "trace.jsonl.gz"
            self.backend.download(stored, path)  # manual zones: reuse detections, no inference
            return path, {"engine": "stored trace", "reanalysis": True}
        self.stage("inference")
        progress = lambda f: self.stage("inference", f)  # noqa: E731
        if self.args.engine == "native":
            details = inference.run_native(self.args.engine_binary, self.args.model, video, info,
                                           work, self.args.target_fps, progress)
        else:
            details = inference.run_python(self.args.profile, self.args.models_dir, video, info,
                                           work, self.args.target_fps, progress)
        plain = work / "trace.jsonl"
        packed = work / "trace.jsonl.gz"
        with plain.open("rb") as src, gzip.open(packed, "wb") as dst:
            shutil.copyfileobj(src, dst)
        return packed, details


def process(args, backend: Backend, heartbeat: Heartbeat, claim: dict) -> None:
    job = Job(args, backend, claim)
    LOG.info("job %s claimed", job.id)
    heartbeat.busy.set()
    work = Path(tempfile.mkdtemp(prefix=f"citylens-{job.id[:8]}-", dir=args.work_dir))
    try:
        job.run(work)
        LOG.info("job %s completed", job.id)
    except LeaseLost:
        LOG.warning("job %s: lease lost, abandoning", job.id)
    except Permanent as error:
        backend.fail(job.id, str(error), retryable=False)
    except Exception as error:  # noqa: BLE001 - reported to the Backend, which retries
        LOG.exception("job %s failed", job.id)
        try:
            backend.fail(job.id, f"{type(error).__name__}: {error}", retryable=True)
        except Exception:  # noqa: BLE001
            LOG.exception("could not report the failure")
    finally:
        heartbeat.busy.clear()
        if not args.keep_work:
            shutil.rmtree(work, ignore_errors=True)


def parse_args(argv=None):
    data = Path(os.environ.get("CITYLENS_VIDEO_DATA", REPO / "dataset.local"))
    p = argparse.ArgumentParser(prog="citylens_video")
    p.add_argument("--backend", default=os.environ.get("CITYLENS_BACKEND_URL", "http://127.0.0.1:8080"))
    p.add_argument("--worker-id", default=os.environ.get("CITYLENS_WORKER_ID", f"gpu-{socket.gethostname()}"))
    p.add_argument("--engine", choices=["native", "python"],
                   default=os.environ.get("CITYLENS_VIDEO_ENGINE", "native"))
    p.add_argument("--engine-binary", type=Path, default=Path(os.environ.get(
        "CITYLENS_ENGINE_BIN", REPO / "engine" / "vision" / "build" / "citylens_vision")))
    p.add_argument("--model", type=Path, default=Path(os.environ.get(
        "CITYLENS_ENGINE_MODEL", data / "models" / "yolox_m_dyn.onnx")))
    p.add_argument("--profile", type=Path, default=REPO / "research" / "advanced_vision" / "configs" / "extreme_cuda.json")
    p.add_argument("--models-dir", type=Path, default=Path(os.environ.get("CITYLENS_MODELS_DIR", data / "models")))
    p.add_argument("--mapillary-model", type=Path, default=None)
    p.add_argument("--target-fps", type=float, default=float(os.environ.get("CITYLENS_VIDEO_FPS", "10")))
    p.add_argument("--max-side", type=int, default=1920)
    p.add_argument("--min-free-mib", type=int, default=2500)
    p.add_argument("--nvenc", action="store_true")
    p.add_argument("--work-dir", type=Path, default=None)
    p.add_argument("--keep-work", action="store_true")
    p.add_argument("--poll", type=float, default=5.0)
    p.add_argument("--once", action="store_true", help="process at most one job and exit")
    return p.parse_args(argv)


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    args = parse_args(argv)
    token = os.environ.get("CITYLENS_SERVICE_TOKEN")
    if not token:
        raise SystemExit("CITYLENS_SERVICE_TOKEN is required")
    backend = Backend(args.backend, token, args.worker_id)
    heartbeat = Heartbeat(backend, args.engine, args.min_free_mib, interval=15)
    heartbeat.beat()
    heartbeat.start()
    LOG.info("worker %s, engine %s, GPU %s", args.worker_id, args.engine, heartbeat.gpu)
    while True:
        claim = None
        if heartbeat.gpu.get("available"):
            try:
                claim = backend.claim()
            except Exception as error:  # noqa: BLE001
                LOG.warning("claim failed: %s", error)
        if claim:
            process(args, backend, heartbeat, claim)
            if args.once:
                return 0
            heartbeat.beat()
            continue
        if args.once and not heartbeat.gpu.get("available"):
            LOG.warning("GPU unavailable: %s", heartbeat.gpu.get("reason"))
        time.sleep(args.poll)
