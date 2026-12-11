"""Live worker: Rutube HLS -> CityLens vision engine -> processed HLS + REST ingest.

The vision part is the engine from research/advanced_vision unchanged
(FrameProcessor: YOLOX ONNX + tiles + ByteTrackDt + zone/line counting, Renderer).
This module only feeds it live frames with stream timestamps, keeps it real-time
(newest frame only) and publishes the results.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import secrets
import sys
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np

from . import gpu, payloads, rutube
from .backend import BackendClient
from .capture import CaptureConfig, LiveCapture
from .hls import HlsConfig, HlsWriter
from .resources import ResourceSampler
from .visibility import LiveVisibility, signal_lost

ROOT = Path(__file__).resolve().parents[3]

from citylens_vision.counting import ZoneCounter  # noqa: E402
from citylens_vision.pipeline import FrameProcessor, load_profile, load_scene  # noqa: E402
from citylens_vision.render import Renderer  # noqa: E402
from citylens_vision.tracker import ByteTrackDt, IouTracker, TrackerConfig  # noqa: E402
from citylens_vision.types import CLASS_NAMES  # noqa: E402

log = logging.getLogger("citylens_live")

PERSON = 0
ZONE_COLORS = {"sidewalk": (255, 200, 0), "crosswalk": (255, 255, 255)}


@dataclass
class Rates:
    """Sliding-window rates and latencies for the HUD and telemetry."""
    window_s: float = 5.0
    infer_times: deque = field(default_factory=lambda: deque(maxlen=200))
    latencies_ms: deque = field(default_factory=lambda: deque(maxlen=200))

    def add(self, now: float, latency_ms: float) -> None:
        self.infer_times.append(now)
        self.latencies_ms.append(latency_ms)

    def inference_fps(self, now: float) -> float | None:
        ts = [t for t in self.infer_times if now - t <= self.window_s]
        if len(ts) < 2:
            return None
        return (len(ts) - 1) / max(ts[-1] - ts[0], 1e-6)

    def latency_p50(self) -> float | None:
        return float(np.median(self.latencies_ms)) if self.latencies_ms else None


def resolve_path(p: str) -> Path:
    p = os.path.expandvars(p)
    path = Path(p)
    return path if path.is_absolute() else ROOT / path


def new_session(camera_id: str) -> str:
    return f"{camera_id}-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{secrets.token_hex(3)}"


def observed_increment(previous_arrival: float | None, arrival: float, target_fps: float) -> float:
    """Count only captured time; never bridge a long outage with observed seconds."""
    period = 1.0 / max(target_fps, 0.1)
    gap = arrival - previous_arrival if previous_arrival is not None else period
    return min(max(gap, 0.0), period)


class LiveWorker:
    def __init__(self, cfg: dict, *, no_backend: bool = False, duration_s: float | None = None,
                 drop_at_s: list[float] | None = None, metrics_path: Path | None = None,
                 window: bool = False):
        self.cfg = cfg
        self.camera_id = cfg["camera"]["id"]
        self.worker_id = cfg["worker_id"]
        self.duration_s = duration_s
        self.drop_at = sorted(drop_at_s or [])
        self.intervals = {"heartbeat_s": 10, "telemetry_s": 2, "occupancy_s": 5, "visibility_s": 1,
                          **cfg.get("intervals", {})}
        src = cfg["source"]
        if src.get("kind", "rutube") != "rutube":
            raise ValueError("only source.kind = rutube is supported by this worker")
        self.max_height = int(src.get("max_height", 1080))
        self.http = __import__("requests").Session()
        first = rutube.resolve(src["address"], self.max_height, self.http)  # fails fast if not live / DRM
        log.info("source: %s | %s | %dx%d via %s", first.title, first.author, first.width, first.height,
                 rutube.redact(first.media_url))
        self.width, self.height = first.width, first.height
        self.source_title = first.title
        self._first_url = first.media_url

        self.scene_path = resolve_path(cfg["scene"])
        self.scene_raw = json.loads(self.scene_path.read_text(encoding="utf-8-sig"))
        self.profile = load_profile(resolve_path(cfg["profile"]))
        work_dir = resolve_path(cfg.get("work_dir", "dataset.local/live-stream"))
        gpu.prepare(self.profile["detector"].get("device", "cpu"), work_dir / "trt-cache")
        scene = load_scene(self.scene_path, self.width, self.height)
        models = resolve_path(cfg.get("models_dir", "${CITYLENS_MODELS_DIR}"))
        self.proc = FrameProcessor(self.profile, models, self.width, self.height, scene)
        det_spec = self.profile["detector"]
        if det_spec.get("device") == "tensorrt":
            model_dir = Path(os.environ.get("CITYLENS_MODELS_DIR", models))
            gpu.attach_trt_cache(self.proc.detector, model_dir / det_spec["file"], work_dir / "trt-cache",
                                 int(det_spec.get("max_batch") or len(self.proc.windows)),
                                 self.proc.detector.info.input_size)
        t = time.perf_counter()
        self.proc.detect(np.zeros((self.height, self.width, 3), np.uint8))  # build / load engines before going live
        log.info("detector ready in %.1f s: %s, %d windows", time.perf_counter() - t, self.profile["name"],
                 len(self.proc.windows))
        self.lines = scene["lines"]
        self.line_ids = [l["id"] for l in self.scene_raw["lines"]]
        self.zone_ids = [z["id"] for z in self.scene_raw["zones"]]
        self.zone_kinds = [z.get("kind", "zone") for z in self.scene_raw["zones"]]
        self.provider = gpu.executed_provider(self.proc.detector, det_spec.get('device', 'cpu'))
        self.vis = LiveVisibility([np.asarray(z["polygon"]) for z in self.scene_raw["zones"]])
        self.renderer = Renderer(trail_len=int(cfg.get("trail_frames", 20)))

        out = cfg.get("output", {})
        media_root = resolve_path(out.get("media_root", "media.local"))
        self.out_dir = media_root / self.camera_id
        self.out_fps = int(out.get("fps", 10))
        self.hls = HlsWriter(HlsConfig(self.out_dir, self.width, self.height, fps=self.out_fps,
                                       segment_s=int(out.get("segment_s", 2)), list_size=int(out.get("list_size", 6)),
                                       encoder=out.get("encoder", "auto"), bitrate=out.get("bitrate", "4M")))
        self.capture = LiveCapture(self._resolve_url, CaptureConfig(self.width, self.height,
                                   stall_timeout_s=float(src.get("stall_timeout_s", 12))), refused=rutube.SourceRefused)
        be = cfg.get("backend", {})
        token = os.environ.get(be.get("token_env", "CITYLENS_SERVICE_TOKEN"))
        url = None if no_backend else be.get("url")
        if url and not token:
            raise SystemExit(f"backend enabled but ${be.get('token_env', 'CITYLENS_SERVICE_TOKEN')} is not set")
        self.backend = BackendClient(url, token, event_spool=work_dir / 'event-outbox.sqlite3')
        self.resources = ResourceSampler()
        self.rates = Rates()
        self.metrics_path = metrics_path
        self.window = window
        self.window_title = 'CityLens LIVE | Python vision worker'
        self.window_state = {'boxes': True, 'trails': True, 'segmentation': True,
                             'visibility': True, 'original': False}
        self.window_trails: dict[int, deque] = {}
        self.window_last_draw = None
        self.window_fps = 0.0
        self.mask_path = work_dir / self.camera_id / 'mapillary-ground.npz'
        self.mask_samples = []
        self.mask_next_sample = 0.0
        self.mask_process = None
        self.mask_layers = None
        self.calibration_rows = []
        self.calibration_started = None
        self.calibration_process = None
        self.calibration_status = {}
        self.calibration_directory = None
        self.top_view = None
        self.useful_mask = None
        self.show_top = False
        self.flow_samples = deque()
        self.flow_previous = None
        self.sidewalk_gate = next((line['name'] for line in self.scene_raw['lines']
                                   if line['id'].endswith('-line-sidewalk')), None)
        self._metrics_f = None
        self.session = new_session(self.camera_id)
        self.seq = 0
        self.event_seq = 0
        self.processed = 0
        self.connection = 0
        self.t0_media = None
        self.zone_samples: list[list[int]] = [[] for _ in self.zone_ids]
        self.observed_s = 0.0
        self.last_observation_arrival: float | None = None
        self.totals = {lid: {"forward": 0, "backward": 0} for lid in self.line_ids}
        self.last_vis = {"status": "unknown", "coverage": None, "issues": [], "blind_zones": []}
        self.last_res: dict = {}
        self.stop_flag = threading.Event()
        self._det_q: queue.Queue = queue.Queue(maxsize=1)
        self._stage_dets = None

    # ---- setup -----------------------------------------------------------------------
    def _resolve_url(self) -> str:
        if self._first_url:  # reuse the URL resolved at start once
            url, self._first_url = self._first_url, None
            return url
        return rutube.resolve(self.cfg["source"]["address"], self.max_height, self.http).media_url

    def _reset_session(self) -> None:
        """New connection: never join tracks across a gap. Counters of the HUD survive."""
        tcfg = self.profile.get("tracker", {})
        if tcfg.get("kind", "bytetrack_dt") == "bytetrack_dt":
            self.proc.tracker = ByteTrackDt(TrackerConfig.from_dict(tcfg.get("params", {})))
        else:
            self.proc.tracker = IouTracker(**tcfg.get("params", {}))
        scene = load_scene(self.scene_path, self.width, self.height)
        for new, old in zip(scene["lines"], self.lines):
            new.counts = old.counts
        self.lines = self.proc.lines = scene["lines"]
        self.proc.zone_counters = [ZoneCounter(z, **self.profile.get("zone_counter", {})) for z in scene["zones"]]
        self.renderer = Renderer(trail_len=int(self.cfg.get("trail_frames", 20)))
        self.session = new_session(self.camera_id)
        self.t0_media = None
        self.zone_samples = [[] for _ in self.zone_ids]
        self.observed_s = 0.0
        self.last_observation_arrival = None
        log.info("new session %s", self.session)

    # ---- main loop --------------------------------------------------------------------
    def run(self) -> int:
        if self.metrics_path:
            self.metrics_path.parent.mkdir(parents=True, exist_ok=True)
            self._metrics_f = open(self.metrics_path, "a", encoding="utf-8")
        target = float(self.cfg.get("target_inference_fps", self.out_fps))
        self.backend.setup(payloads.worker(self.worker_id, self.provider, None),
                           payloads.camera(self.cfg, self.worker_id, target),
                           payloads.zones(self.camera_id, self.scene_raw))
        self.backend.start()
        self.hls.start()
        self.capture.start()
        if self.window:
            cv2.namedWindow(self.window_title, cv2.WINDOW_NORMAL | cv2.WINDOW_KEEPRATIO)
            cv2.resizeWindow(self.window_title, 1440, 850)
            cv2.imshow(self.window_title, self._no_signal_frame())
            cv2.waitKey(1)
        # Stage 1 (thread): newest frame -> detector. Stage 2 (here): tracker, counting, drawing,
        # publishing. A one-slot queue between them: the detector works on frame N+1 while
        # frame N is tracked and drawn, and nothing piles up when either stage is slow.
        self.proc.detect = lambda _img: self._stage_dets  # engine's step() then tracks these detections
        det_thread = threading.Thread(target=self._detect_loop, name="detector", daemon=True)
        det_thread.start()
        started = time.monotonic()
        next_hb = next_tel = next_occ = next_vis = next_res = next_prune = 0.0
        last_frame_t = time.monotonic()
        occ_since = time.time()
        rc = 0
        try:
            while not self.stop_flag.is_set():
                now_m = time.monotonic()
                run_s = now_m - started
                if self.duration_s is not None and run_s >= self.duration_s:
                    break
                if self.drop_at and run_s >= self.drop_at[0]:
                    self.drop_at.pop(0)
                    self.capture.simulate_drop()
                if self.capture.fatal:
                    log.error("stopping: %s", self.capture.fatal)
                    rc = 3
                    break
                try:
                    frame, self._stage_dets = self._det_q.get(timeout=0.5)
                except queue.Empty:
                    frame = None
                now = time.time()
                if now_m >= next_prune:
                    next_prune = now_m + 60.0
                    self._prune_state()
                if now_m >= next_res:
                    next_res = now_m + 2.0
                    self.last_res = self.resources.sample()
                if frame is None:
                    if time.monotonic() - last_frame_t > 3.0:  # no signal: keep HLS alive with a notice
                        self.last_vis = signal_lost()
                        self._clear_line_history()
                        self.hls.submit(self._no_signal_frame())
                        if self.window:
                            cv2.imshow(self.window_title, self._no_signal_frame())
                            if cv2.waitKey(1) & 0xff == 27:
                                self.stop_flag.set()
                        if now_m >= next_occ:
                            next_occ = now_m + self.intervals['occupancy_s']
                            self._flush_occupancy(now, occ_since)
                            occ_since = now
                    if now_m >= next_hb:
                        next_hb = now_m + self.intervals["heartbeat_s"]
                        self._heartbeat(None)
                    if now_m >= next_tel:
                        next_tel = now_m + self.intervals["telemetry_s"]
                        self._telemetry(now, None)
                    continue
                last_frame_t = time.monotonic()
                if frame.connection != self.connection:
                    if self.connection:
                        self._flush_occupancy(now, occ_since)
                        self._reset_session()
                    self.connection = frame.connection
                    occ_since = now
                if self.t0_media is None:
                    self.t0_media = frame.media_t
                media_rel = frame.media_t - self.t0_media
                current_vis = self.vis.assess(frame.image, frame.media_t)
                reliable = current_vis['status'] in {'healthy', 'degraded'}
                self.last_vis = current_vis
                if not reliable:
                    self._clear_line_history()
                original_lines = self.proc.lines
                if not reliable:
                    self.proc.lines = []
                try:
                    dets, tracks, events = self.proc.step(frame.image, frame.media_t)
                finally:
                    self.proc.lines = original_lines
                self.processed += 1
                if reliable:
                    self.observed_s += observed_increment(self.last_observation_arrival, frame.arrival, target)
                    self.last_observation_arrival = frame.arrival
                    for zi, zc in enumerate(self.proc.zone_counters):
                        self.zone_samples[zi].append(zc.inside_now(tracks, PERSON))
                else:
                    self.last_observation_arrival = None
                for (line_name, tid, cls, direction, _t) in events:
                    self._event(line_name, tid, cls, direction, tracks, frame.arrival, media_rel)
                if self.window:
                    clock = time.monotonic()
                    if self.last_vis['status'] == 'healthy':
                        if self.flow_previous is not None and clock - self.flow_previous <= 1:
                            crossings = sum(name == self.sidewalk_gate and cls == PERSON
                                            for name, _, cls, _, _ in events)
                            self.flow_samples.append((clock, clock-self.flow_previous, crossings))
                        self.flow_previous = clock
                    else:
                        self.flow_previous = None
                    while self.flow_samples and clock-self.flow_samples[0][0] > 60:
                        self.flow_samples.popleft()
                if now_m >= next_vis:
                    next_vis = now_m + self.intervals["visibility_s"]
                    self.backend.post("/ingest/visibility", payloads.visibility(
                        camera_id=self.camera_id, worker_id=self.worker_id, session_id=self.session,
                        epoch_s=frame.arrival, source_time_ms=media_rel * 1000, vis=self.last_vis))
                img = self._render(frame.image, tracks)
                done = time.time()
                latency_ms = (done - frame.arrival) * 1000
                self.rates.add(time.monotonic(), latency_ms)
                self.hls.submit(img)
                if self.window:
                    self._show_window(frame.image, tracks, latency_ms)
                    if self.stop_flag.is_set():
                        break
                if now_m >= next_occ:
                    next_occ = now_m + self.intervals["occupancy_s"]
                    self._flush_occupancy(frame.arrival, occ_since, media_rel)
                    occ_since = frame.arrival
                if now_m >= next_hb:
                    next_hb = now_m + self.intervals["heartbeat_s"]
                    self._heartbeat(self.rates.inference_fps(time.monotonic()))
                if now_m >= next_tel:
                    next_tel = now_m + self.intervals["telemetry_s"]
                    self._telemetry(frame.arrival, media_rel, tracks)
        except KeyboardInterrupt:
            log.info("interrupted")
        finally:
            self._flush_occupancy(time.time(), occ_since)
            self.stop_flag.set()
            det_thread.join(timeout=5)
            self.capture.stop()
            self.hls.stop()
            self.backend.stop()
            if self.window:
                cv2.destroyWindow(self.window_title)
            if self._metrics_f:
                self._metrics_f.close()
        return rc

    def _detect_loop(self) -> None:
        key = None
        while not self.stop_flag.is_set():
            f = self.capture.latest(key, timeout=0.5)
            if f is None:
                continue
            key = (f.connection, f.index)
            try:
                dets = FrameProcessor.detect(self.proc, f.image)
            except Exception:  # keep the stream alive; the failure is visible as a drop in inference fps
                log.exception("detection failed")
                continue
            while not self.stop_flag.is_set():
                try:
                    self._det_q.put((f, dets), timeout=0.5)
                    break
                except queue.Full:
                    continue

    def _prune_state(self) -> None:
        """Forget per-track bookkeeping of tracks that ended, so a 24/7 run does not grow memory."""
        alive = {t.tid for t in getattr(self.proc.tracker, "tracks", [])}
        for ln in self.lines:
            for tid in [k for k in ln._side if k not in alive]:
                del ln._side[tid]
            ln._counted = {k for k in ln._counted if k[0] in alive}
        for zc in self.proc.zone_counters:
            for d in (zc._obs, zc.counted):
                for tid in [k for k in d if k not in alive]:
                    del d[tid]
        self.proc.timer.samples.clear()

    def _clear_line_history(self) -> None:
        for line in self.lines:
            line._side.clear()

    # ---- outputs -----------------------------------------------------------------------
    def _event(self, line_name, tid, cls, direction, tracks, arrival, media_rel) -> None:
        idx = next(i for i, l in enumerate(self.lines) if l.name == line_name)
        lid = self.line_ids[idx]
        self.totals[lid][direction] += 1
        score = next((t.score for t in tracks if t.tid == tid), 0.0)
        self.event_seq += 1
        ev = payloads.line_event(
            event_id=f"{self.session}-e{self.event_seq}", camera_id=self.camera_id, worker_id=self.worker_id,
            session_id=self.session, zone_id=lid, epoch_s=arrival, source_time_ms=media_rel * 1000,
            track_id=f"{self.session}-t{tid}", object_class=CLASS_NAMES[cls], direction=direction,
            confidence=float(score), visibility_status=self.last_vis["status"])
        self.backend.post("/ingest/events", ev)
        self._metric({"kind": "event", **ev})

    def _flush_occupancy(self, epoch_s: float, since: float, media_rel: float | None = None) -> None:
        observed = min(self.observed_s, max(epoch_s - since, 0.0))
        for zi, zid in enumerate(self.zone_ids):
            samples = self.zone_samples[zi]
            count = int(round(float(np.mean(samples)))) if samples and observed >= 0.001 else None
            occ = payloads.occupancy(
                camera_id=self.camera_id, worker_id=self.worker_id, zone_id=zid, session_id=self.session,
                epoch_s=epoch_s, source_time_ms=(media_rel or 0.0) * 1000, observed_s=observed,
                people_count=count, visibility=self.last_vis)
            self.backend.post("/ingest/occupancy", occ)
            self._metric({"kind": "occupancy", **occ})
        self.zone_samples = [[] for _ in self.zone_ids]
        self.observed_s = 0.0
        self.last_observation_arrival = None

    def _heartbeat(self, fps: float | None) -> None:
        self.backend.post(f"/workers/{self.worker_id}/heartbeat", payloads.worker(self.worker_id, self.provider, fps))

    def _telemetry(self, epoch_s: float, media_rel: float | None, tracks=()) -> None:
        active: dict[str, int] = {}
        for t in tracks:
            active[CLASS_NAMES[t.cls]] = active.get(CLASS_NAMES[t.cls], 0) + 1
        fps = self.rates.inference_fps(time.monotonic())
        tel = payloads.telemetry(
            camera_id=self.camera_id, worker_id=self.worker_id, session_id=self.session, sequence=self.seq,
            epoch_s=epoch_s, source_time_ms=None if media_rel is None else media_rel * 1000,
            source_fps=self.capture.source_fps(), inference_fps=fps,
            target_fps=float(self.cfg.get("target_inference_fps", self.out_fps)),
            latency_ms=self.rates.latency_p50(), dropped=self.capture.dropped, processed=self.processed,
            active_objects=active, provider=self.provider, vis=self.last_vis, res=self.last_res)
        self.seq += 1
        self.backend.post("/ingest/telemetry", tel)
        self._metric({"kind": "telemetry", "connected": self.capture.connected,
                      "reconnects": self.capture.reconnects, "decoded": self.capture.decoded,
                      "hls_frames": self.hls.frames_out, "hls_restarts": self.hls.restarts,
                      "backend": vars(self.backend.stats) | {"pending": self.backend.pending()},
                      "resources": self.last_res, **tel})

    def _metric(self, rec: dict) -> None:
        if self._metrics_f:
            self._metrics_f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
            self._metrics_f.flush()

    # ---- drawing -------------------------------------------------------------------------
    def _render(self, image: np.ndarray, tracks) -> np.ndarray:
        fps = self.rates.inference_fps(time.monotonic())
        src_fps = self.capture.source_fps()
        lat = self.rates.latency_p50()
        header = (f"LIVE {datetime.now(timezone.utc):%H:%M:%S} UTC | src {src_fps or 0:.1f} fps | "
                  f"inference {fps or 0:.1f} fps | {lat or 0:.0f} ms | {self.provider}")
        img = self._draw_zones(image)
        # zone fill is drawn here (per kind); the engine renderer draws lines, trails, boxes, HUD
        out = self.renderer.draw(img, tracks, [], self.lines, header)
        persons = sum(1 for t in tracks if t.cls == PERSON)
        rows = [f"people in view: {persons}"]
        for zi, zc in enumerate(self.proc.zone_counters):
            rows.append(f"{self.zone_ids[zi].replace(self.camera_id + '-', '')}: {zc.inside_now(tracks, PERSON)} now")
        rows.append(f"visibility: {self.last_vis['status']}"
                    + (f" {self.last_vis['coverage']:.0%}" if self.last_vis.get('coverage') is not None else "")
                    + (f" ({', '.join(self.last_vis['issues'])})" if self.last_vis['issues'] else ""))
        rows.append(f"dropped (stale) frames: {self.capture.dropped}  reconnects: {self.capture.reconnects}")
        x0 = out.shape[1] - 560
        cv2.rectangle(out, (x0 - 8, 52), (out.shape[1] - 8, 60 + 24 * len(rows)), (0, 0, 0), -1)
        for i, r in enumerate(rows):
            cv2.putText(out, r, (x0, 74 + 24 * i), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 1, cv2.LINE_AA)
        return out

    def _draw_zones(self, image: np.ndarray) -> np.ndarray:
        overlay = image.copy()
        polys = []
        for zc, kind in zip(self.proc.zone_counters, self.zone_kinds):
            pts = zc.zone.polygon.astype(np.int32)
            polys.append((pts, ZONE_COLORS.get(kind, (255, 200, 0)), zc.zone.name))
            cv2.fillPoly(overlay, [pts], ZONE_COLORS.get(kind, (255, 200, 0)))
        out = cv2.addWeighted(overlay, 0.15, image, 0.85, 0)
        for pts, color, _name in polys:
            cv2.polylines(out, [pts], True, color, 2, cv2.LINE_AA)
        return out

    def _no_signal_frame(self) -> np.ndarray:
        img = np.zeros((self.height, self.width, 3), np.uint8)
        msg = f"SOURCE SIGNAL LOST - reconnecting ({self.capture.reconnects})  {datetime.now(timezone.utc):%H:%M:%S} UTC"
        cv2.putText(img, msg, (40, self.height // 2), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (0, 0, 255), 2, cv2.LINE_AA)
        return img

    def _show_window(self, frame: np.ndarray, tracks, latency_ms: float) -> None:
        """Diagnostic viewer; only real current observations are counted or boxed."""
        now = time.monotonic()
        self._update_window_masks(frame, now)
        self._update_window_calibration(tracks, now)
        if self.window_last_draw is not None:
            dt = max(now - self.window_last_draw, 1e-6)
            self.window_fps = .8 * self.window_fps + .2 / dt
        self.window_last_draw = now
        scale = min(1.0, 1440 / frame.shape[1])
        image = cv2.resize(frame, (round(frame.shape[1]*scale), round(frame.shape[0]*scale)))
        h, w = image.shape[:2]
        state = self.window_state
        if not state['original']:
            if state['segmentation'] and self.mask_layers is not None:
                overlay = image.copy()
                for mask, color in self.mask_layers:
                    overlay[cv2.resize(mask, (w,h), interpolation=cv2.INTER_NEAREST) > 0] = color
                image = cv2.addWeighted(image, .77, overlay, .23, 0)
            if state['visibility']:
                mask = image.copy()
                polygons = []
                for polygon in self.last_vis.get('blind_zones', []):
                    points = np.array([(round(p['x']*w), round(p['y']*h)) for p in polygon], np.int32)
                    if len(points) >= 3:
                        polygons.append(points)
                if polygons:
                    cv2.fillPoly(mask, polygons, (40, 35, 205))
                    image = cv2.addWeighted(image, .70, mask, .30, 0)
            for zc, kind in zip(self.proc.zone_counters, self.zone_kinds):
                points = np.rint(zc.zone.polygon*scale).astype(np.int32)
                cv2.polylines(image, [points], True, ZONE_COLORS.get(kind, (255, 200, 0)), 1, cv2.LINE_AA)
            for line, label in zip(self.lines, self.line_ids):
                a = tuple(np.rint(np.asarray(line.a)*scale).astype(int))
                b = tuple(np.rint(np.asarray(line.b)*scale).astype(int))
                cv2.line(image, a, b, (50, 180, 255), 2, cv2.LINE_AA)
                totals = self.totals[label]
                cv2.putText(image, f"{label}: +{totals['forward']} -{totals['backward']}",
                            (max(0,a[0]), max(105,a[1]-4)), cv2.FONT_HERSHEY_SIMPLEX,
                            .45, (245, 245, 245), 1, cv2.LINE_AA)
            if state['trails']:
                for tr in tracks:
                    point = ((tr.box[0]+tr.box[2])*.5*scale, tr.box[3]*scale)
                    history = self.window_trails.setdefault(tr.tid, deque(maxlen=20))
                    if history and np.hypot(point[0]-history[-1][0], point[1]-history[-1][1]) > max(10, (tr.box[3]-tr.box[1])*scale*.6):
                        history.clear()
                    history.append(point)
                    if len(history) > 1:
                        cv2.polylines(image, [np.rint(history).astype(np.int32)], False,
                                      (40, 220, 245), 2, cv2.LINE_AA)
                alive = {tr.tid for tr in tracks}
                self.window_trails = {tid: history for tid, history in self.window_trails.items() if tid in alive}
            if state['boxes']:
                from citylens_vision.render import COLORS
                for tr in tracks:
                    box = np.rint(np.asarray(tr.box)*scale).astype(int)
                    x0,y0,x1,y1 = box
                    color = COLORS[CLASS_NAMES[tr.cls]]
                    cv2.rectangle(image, (x0,y0), (x1,y1), color, 2, cv2.LINE_AA)
                    cv2.circle(image, ((x0+x1)//2, y1), 3, color, -1)
                    cv2.putText(image, f'{CLASS_NAMES[tr.cls]} {tr.tid}', (x0, max(110,y0-4)),
                                cv2.FONT_HERSHEY_SIMPLEX, .43, color, 1, cv2.LINE_AA)
        rows = [f'CityLens LIVE | Python YOLOX-M + ByteTrackDt | {self.provider} | {self.profile["name"]}',
                f'Inference {self.rates.inference_fps(now) or 0:.1f} FPS | display {self.window_fps:.1f} FPS | latency {latency_ms:.0f} ms | dropped {self.capture.dropped}',
                f'Connection {"ONLINE" if self.capture.connected else "OFFLINE"} | people {sum(t.cls == PERSON for t in tracks)} | vehicles {sum(t.cls != PERSON for t in tracks)} | visibility {self.last_vis["status"]}',
                f'1 boxes | 2 trails | 3 Mapillary {"ready" if self.mask_layers else "N/A"} | 4 visibility | 5 original | B profile N/A | Esc exit']
        status = self.calibration_status
        dims = status.get('dimensions', {}) if status.get('status') == 'valid' else {}
        dims = dims or {}
        area = dims.get('area_m2')
        people = None
        if self.useful_mask is not None:
            mh, mw = self.useful_mask.shape
            people = sum(tr.cls == PERSON and self.useful_mask[
                int(np.clip(round(tr.box[3]), 0, mh-1)),
                int(np.clip(round((tr.box[0]+tr.box[2])/2), 0, mw-1))] > 0 for tr in tracks)
        density = f'{people / area:.3f}' if area and people is not None and self.last_vis['status'] == 'healthy' else 'N/A'
        observed = sum(row[1] for row in self.flow_samples)
        flow = 'N/A'
        if dims and self.sidewalk_gate and observed >= 30 and self.last_vis['status'] == 'healthy':
            flow = f'{60 * sum(row[2] for row in self.flow_samples) / observed:.1f}'
        rows.append(f"Length {dims.get('length_m') or 'N/A'} m | width {dims.get('width_m') or 'N/A'} m | area {area or 'N/A'} m2 | density {density} ppl/m2 | sidewalk flow {flow} ppl/min")
        ranges = status.get('ranges') if dims else None
        rows.append(f"Calibration: {status.get('status', 'collecting')} | {status.get('reason') or 'awaiting verified geometry'} | T top view")
        if ranges:
            rows.append(f"Uncertainty: L {ranges.get('length_m')} W {ranges.get('width_m')} A {ranges.get('area_m2')}")
        if self.show_top:
            if self.top_view is not None:
                image = cv2.resize(self.top_view, (w,h))
            else:
                rows.append('Top view N/A | verified scale required')
        cv2.rectangle(image, (0,0), (w,23*len(rows)+3), (23,28,33), -1)
        for i,row in enumerate(rows):
            cv2.putText(image, row, (12,20+23*i), cv2.FONT_HERSHEY_SIMPLEX,
                        .48, (235,240,245), 1, cv2.LINE_AA)
        cv2.imshow(self.window_title, image)
        key = cv2.waitKey(1) & 0xff
        mapping = {ord('1'):'boxes',ord('2'):'trails',ord('3'):'segmentation',
                   ord('4'):'visibility',ord('5'):'original'}
        if key in mapping:
            state[mapping[key]] = not state[mapping[key]]
        elif key in (ord('t'), ord('T')):
            self.show_top = not self.show_top
        elif key == 27 or cv2.getWindowProperty(self.window_title, cv2.WND_PROP_VISIBLE) < 1:
            self.stop_flag.set()

    def _update_window_masks(self, frame: np.ndarray, now: float) -> None:
        if self.mask_layers is not None:
            return
        if self.mask_process is not None and self.mask_process.poll() is None:
            return
        if self.mask_path.exists() and self.mask_path.with_suffix('.json').exists():
            with np.load(self.mask_path) as data:
                self.mask_layers = [(data[key], color) for key, color in (
                    ('road', (165,95,35)), ('sidewalk', (65,190,95)),
                    ('crosswalk_candidates', (215,210,65)), ('obstacles', (155,80,155)))]
            return
        model = ROOT / 'dataset.local/models/mapillary'
        if self.mask_process is not None or not model.is_dir() or now < self.mask_next_sample:
            return
        self.mask_path.parent.mkdir(parents=True, exist_ok=True)
        path = self.mask_path.parent / f'raw-{len(self.mask_samples)}.png'
        ok, encoded = cv2.imencode('.png', frame)
        if not ok:
            return
        path.write_bytes(encoded.tobytes())
        self.mask_samples.append(str(path))
        self.mask_next_sample = now + 4
        if len(self.mask_samples) == 3:
            self.mask_process = subprocess.Popen([sys.executable,
                str(ROOT / 'research/advanced_vision/tools/cache_mapillary.py'),
                '--images', *self.mask_samples, '--model', str(model),
                '--output', str(self.mask_path)])

    def _update_window_calibration(self, tracks, now: float) -> None:
        if self.calibration_status or not self.scene_raw['zones']:
            return
        directory = self.mask_path.parent / f'calibration-{self.session}'
        if self.calibration_process is not None:
            if self.calibration_process.poll() is not None:
                directory = self.calibration_directory
                status = directory / 'status.json'
                self.calibration_status = (json.loads(status.read_text(encoding='utf-8')) if status.exists()
                    else {'status': 'unavailable', 'reason': 'calibration process failed'})
                if self.calibration_status.get('status') == 'valid':
                    for attr, path, mode in (
                        ('top_view', directory / 'fit/birdseye-grid.jpg', cv2.IMREAD_COLOR),
                        ('useful_mask', directory / 'useful.png', cv2.IMREAD_GRAYSCALE),
                    ):
                        if path.is_file():
                            setattr(self, attr, cv2.imdecode(np.fromfile(path, dtype=np.uint8), mode))
            return
        if self.calibration_started is None:
            self.calibration_started = now
        if (self.calibration_rows and now - self.calibration_rows[-1]['clock'] < .5):
            return
        width, height = self.width - 1, self.height - 1
        boxes = []
        if self.last_vis['status'] == 'healthy':
            for track in tracks:
                x0, y0, x1, y1 = map(float, track.box)
                boxes.append({'id': track.tid, 'class': CLASS_NAMES[track.cls], 'score': float(track.score),
                              'bbox': [x0/width, y0/height, (x1-x0)/width, (y1-y0)/height]})
        self.calibration_rows.append({'clock': now, 'session': self.session,
                                      'frame': round((now-self.calibration_started)*1000), 'tracks': boxes})
        if len(self.calibration_rows) > 120:
            self.calibration_rows.pop(0)
        if self.mask_layers is None or now - self.calibration_started < 45:
            return
        frames = directory / 'frames'
        frames.mkdir(parents=True, exist_ok=True)
        for sample in sorted(self.mask_path.parent.glob('raw-*.png')):
            (frames / sample.name).write_bytes(sample.read_bytes())
        zone = self.scene_raw['zones'][0]
        (directory / 'input.json').write_text(json.dumps({
            'size': [self.width, self.height], 'camera': self.camera_id, 'zone': zone['id'],
            'polygon': zone['polygon'], 'mapillary': os.path.relpath(self.mask_path, ROOT)}), encoding='utf-8')
        (directory / 'tracks.jsonl').write_text(''.join(
            json.dumps(row) + '\n' for row in self.calibration_rows), encoding='utf-8')
        self.calibration_process = subprocess.Popen([sys.executable,
            'workers/live_stream/calibrate_live.py', os.path.relpath(directory, ROOT)], cwd=ROOT)
        self.calibration_directory = directory
