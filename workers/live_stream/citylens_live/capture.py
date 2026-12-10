"""Live HLS capture through FFmpeg with a single-slot frame buffer and reconnection.

FFmpeg reads the stream at its native rate (`-re`), decodes to raw BGR on stdout and
prints each frame's presentation time through the `showinfo` filter on stderr. The
reader keeps only the newest frame: when inference is slower than the source, older
frames are overwritten and counted as dropped, so nothing accumulates.

Every (re)connection resolves the source again, because signed stream URLs expire.
A stall watchdog restarts FFmpeg when no frame arrives for `stall_timeout_s`.
"""

from __future__ import annotations

import logging
import re
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable

import numpy as np

log = logging.getLogger(__name__)

_PTS_RE = re.compile(rb"\bn:\s*(\d+)\s+pts:\s*-?\d+\s+pts_time:\s*(-?[\d.]+)")


@dataclass(frozen=True)
class Frame:
    image: np.ndarray
    media_t: float  # seconds, stream PTS: used for the tracker's dt
    arrival: float  # time.time() when the frame left the decoder (UTC epoch)
    connection: int  # increases on every reconnect; the tracker resets with it
    index: int  # frame number within the connection


@dataclass(frozen=True)
class CaptureConfig:
    width: int
    height: int
    stall_timeout_s: float = 12.0
    backoff_min_s: float = 1.0
    backoff_max_s: float = 30.0
    rw_timeout_s: float = 10.0
    ffmpeg: str = "ffmpeg"


def build_command(url: str, cfg: CaptureConfig) -> list[str]:
    return [
        cfg.ffmpeg, "-hide_banner", "-nostdin", "-nostats", "-loglevel", "info",
        "-re",
        "-rw_timeout", str(int(cfg.rw_timeout_s * 1e6)),
        "-live_start_index", "-1",
        "-i", url,
        "-map", "0:v:0", "-an", "-sn",
        "-vf", f"scale={cfg.width}:{cfg.height}:flags=area,showinfo",
        "-fps_mode", "passthrough",
        "-pix_fmt", "bgr24", "-f", "rawvideo", "pipe:1",
    ]


class LiveCapture:
    """Background reader. `resolve()` must return a fresh media URL (it may raise
    rutube.SourceRefused, which stops the capture permanently)."""

    def __init__(self, resolve: Callable[[], str], cfg: CaptureConfig, refused: type[Exception] = RuntimeError):
        self._resolve = resolve
        self._refused = refused
        self.cfg = cfg
        self._cond = threading.Condition()
        self._latest: Frame | None = None
        self._latest_consumed = True
        self._stop = threading.Event()
        self._proc: subprocess.Popen | None = None
        self.connection = 0
        self.connected = False
        self.fatal: str | None = None
        self.decoded = 0
        self.dropped = 0
        self.reconnects = 0
        self.last_error = ""
        self._pts_times: deque[float] = deque(maxlen=64)
        self._thread = threading.Thread(target=self._run, name="capture", daemon=True)

    # ---- public API -------------------------------------------------------------
    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._kill()
        with self._cond:
            self._cond.notify_all()
        self._thread.join(timeout=10)

    def latest(self, after_index: tuple[int, int] | None, timeout: float) -> Frame | None:
        """Newest frame newer than (connection, index); None on timeout."""
        deadline = time.monotonic() + timeout
        with self._cond:
            while not self._stop.is_set():
                f = self._latest
                if f is not None and (after_index is None or (f.connection, f.index) > after_index):
                    self._latest_consumed = True
                    return f
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                self._cond.wait(left)
        return None

    def source_fps(self) -> float | None:
        """From stream timestamps, not arrival times."""
        ts = list(self._pts_times)
        if len(ts) < 8 or ts[-1] <= ts[0]:
            return None
        return (len(ts) - 1) / (ts[-1] - ts[0])

    def simulate_drop(self) -> None:
        """Test hook: kill FFmpeg as if the network dropped."""
        log.warning("simulated source drop")
        self._kill()

    # ---- internals ----------------------------------------------------------------
    def _kill(self) -> None:
        p = self._proc
        if p and p.poll() is None:
            p.kill()

    def _run(self) -> None:
        backoff = self.cfg.backoff_min_s
        while not self._stop.is_set():
            try:
                url = self._resolve()
            except self._refused as e:  # not live / DRM / closed: never retry or bypass
                self.fatal = str(e)
                log.error("source refused: %s", e)
                with self._cond:
                    self._cond.notify_all()
                return
            except Exception as e:  # network / API hiccup: retry with backoff
                self.last_error = f"resolve: {e}"
                log.warning("resolve failed (%s), retry in %.0fs", e, backoff)
                self._stop.wait(backoff)
                backoff = min(backoff * 2, self.cfg.backoff_max_s)
                continue
            got = self._read_connection(url)
            self.connected = False
            if self._stop.is_set():
                break
            self.reconnects += 1
            backoff = self.cfg.backoff_min_s if got else min(backoff * 2, self.cfg.backoff_max_s)
            log.warning("source disconnected (%s); reconnect in %.0fs", self.last_error or "eof", backoff)
            self._stop.wait(backoff)

    def _read_connection(self, url: str) -> int:
        cfg = self.cfg
        frame_bytes = cfg.width * cfg.height * 3
        self.connection += 1
        conn = self.connection
        pts: deque[float] = deque()
        pts_lock = threading.Lock()
        self._proc = proc = subprocess.Popen(
            build_command(url, cfg), stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        last_frame = [time.monotonic()]

        def read_stderr() -> None:
            for line in iter(proc.stderr.readline, b""):
                m = _PTS_RE.search(line)
                if m:
                    with pts_lock:
                        pts.append(float(m.group(2)))
                elif b"rror" in line or b"failed" in line:
                    # never log URLs: they contain signed tokens
                    self.last_error = re.sub(rb"https?://\S+", b"<url>", line.strip()).decode("utf-8", "replace")[:200]

        def watchdog() -> None:
            while proc.poll() is None and not self._stop.is_set():
                if time.monotonic() - last_frame[0] > cfg.stall_timeout_s:
                    self.last_error = f"stall: no frame for {cfg.stall_timeout_s:.0f}s"
                    proc.kill()
                    return
                time.sleep(0.5)

        threading.Thread(target=read_stderr, name="ffmpeg-stderr", daemon=True).start()
        threading.Thread(target=watchdog, name="capture-watchdog", daemon=True).start()
        index = 0
        buf = bytearray(frame_bytes)
        view = memoryview(buf)
        try:
            while not self._stop.is_set():
                n = 0
                while n < frame_bytes:
                    chunk = proc.stdout.readinto(view[n:])
                    if not chunk:
                        return index
                    n += chunk
                arrival = time.time()
                last_frame[0] = time.monotonic()
                img = np.frombuffer(bytes(buf), np.uint8).reshape(cfg.height, cfg.width, 3)
                media_t = None
                for _ in range(50):  # showinfo line normally precedes the frame bytes
                    with pts_lock:
                        if pts:
                            media_t = pts.popleft()
                            break
                    time.sleep(0.002)
                if media_t is None:  # extremely rare: fall back to nominal 25 fps
                    media_t = (self._pts_times[-1] + 0.04) if self._pts_times else 0.0
                self._pts_times.append(media_t)
                if index == 0:
                    self.connected = True
                    self.last_error = ""
                    log.info("connected (connection %d)", conn)
                with self._cond:
                    if self._latest is not None and not self._latest_consumed:
                        self.dropped += 1  # overwritten before inference took it
                    self._latest = Frame(img, media_t, arrival, conn, index)
                    self._latest_consumed = False
                    self._cond.notify_all()
                self.decoded += 1
                index += 1
        finally:
            self._kill()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        return index
