"""Processed HLS output and preview for CityLens media.local/{camera_id}/.

A ticker thread feeds FFmpeg a constant frame rate with the newest rendered frame
(repeated when inference is slower), so the encoded stream is CFR whatever the
inference speed. FFmpeg's HLS muxer writes H.264/yuv420p segments of `segment_s`
seconds (keyframe every segment), a sliding playlist of `list_size` entries with
relative segment names, deletes expired segments and publishes the playlist by
writing a temporary file and renaming it (`temp_file`).
"""

from __future__ import annotations

import logging
import os
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

log = logging.getLogger(__name__)

SEGMENT_PATTERN = "segment-%06d.ts"  # latin letters, digits, hyphen: accepted by CityLens media access
OWN_FILES = ("index.m3u8", "index.m3u8.tmp", "preview.jpg", "preview.tmp.jpg")


@dataclass(frozen=True)
class HlsConfig:
    out_dir: Path
    width: int
    height: int
    fps: int = 10
    segment_s: int = 2
    list_size: int = 6
    encoder: str = "auto"  # auto | h264_nvenc | libx264
    bitrate: str = "4M"
    preview_every_s: float = 2.0
    ffmpeg: str = "ffmpeg"
    stale_after_s: float | None = None


def has_encoder(ffmpeg: str, name: str) -> bool:
    try:
        probe = subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=black:s=256x144:d=0.2",
             "-frames:v", "2", "-c:v", name, "-f", "null", "-"],
            capture_output=True, timeout=20,
        )
        return probe.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def encoder_args(encoder: str, fps: int, segment_s: int, bitrate: str) -> list[str]:
    gop = str(fps * segment_s)
    common = ["-g", gop, "-keyint_min", gop, "-bf", "0", "-pix_fmt", "yuv420p", "-b:v", bitrate,
              "-maxrate", bitrate, "-bufsize", bitrate]
    if encoder == "h264_nvenc":
        return ["-c:v", "h264_nvenc", "-preset", "p4", "-tune", "ll", "-profile:v", "high",
                "-rc", "cbr", "-forced-idr", "1", "-no-scenecut", "1", *common]
    return ["-c:v", "libx264", "-preset", "veryfast", "-tune", "zerolatency", "-profile:v", "high",
            "-threads", "2", "-sc_threshold", "0", *common]


def build_command(cfg: HlsConfig, encoder: str) -> list[str]:
    out = Path(cfg.out_dir)
    return [
        cfg.ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-filter_threads", "1",
        "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{cfg.width}x{cfg.height}", "-framerate", str(cfg.fps),
        "-i", "pipe:0",
        *encoder_args(encoder, cfg.fps, cfg.segment_s, cfg.bitrate),
        "-f", "hls",
        "-hls_start_number_source", "epoch",
        "-hls_time", str(cfg.segment_s),
        "-hls_list_size", str(cfg.list_size),
        "-hls_delete_threshold", "2",
        "-hls_flags", "delete_segments+temp_file+independent_segments+program_date_time",
        "-hls_segment_type", "mpegts",
        "-hls_segment_filename", str(out / SEGMENT_PATTERN),
        str(out / "index.m3u8"),
    ]


def clean_output_dir(out_dir: Path) -> None:
    """Remove only files this writer owns (old playlist, segments, preview)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    for p in out_dir.iterdir():
        if p.is_file() and (p.name in OWN_FILES or (p.name.startswith("segment-") and p.suffix in (".ts", ".tmp"))):
            p.unlink()


def write_jpeg_atomic(path: Path, img: np.ndarray, quality: int = 85) -> None:
    ok, data = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise RuntimeError("JPEG encoding failed")
    tmp = path.with_name("preview.tmp.jpg")
    tmp.write_bytes(data.tobytes())
    for attempt in range(5):  # Windows: the target may be open by a reader for a moment
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.05 * (attempt + 1))
    log.warning("preview.jpg busy, skipped one update")


class HlsWriter:
    def __init__(self, cfg: HlsConfig):
        self.cfg = cfg
        self._lock = threading.Lock()
        self._frame: np.ndarray | None = None
        self._submitted = 0.0
        self._stop = threading.Event()
        self._proc: subprocess.Popen | None = None
        self.encoder = ""
        self.frames_out = 0
        self.restarts = 0
        self.last_error = ""
        self._thread = threading.Thread(target=self._run, name="hls-writer", daemon=True)

    def start(self) -> None:
        clean_output_dir(Path(self.cfg.out_dir))
        want = self.cfg.encoder
        if want == "auto":
            want = "h264_nvenc" if has_encoder(self.cfg.ffmpeg, "h264_nvenc") else "libx264"
        self.encoder = want
        log.info("HLS encoder: %s, %d fps, %d s segments, %d in playlist", want, self.cfg.fps,
                 self.cfg.segment_s, self.cfg.list_size)
        self._thread.start()

    def submit(self, frame: np.ndarray) -> None:
        with self._lock:
            self._frame = frame
            self._submitted = time.monotonic()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=10)
        self._close()

    def _open(self) -> subprocess.Popen:
        return subprocess.Popen(
            build_command(self.cfg, self.encoder), stdin=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    def _close(self) -> None:
        p = self._proc
        self._proc = None
        if p is None:
            return
        try:
            p.stdin.close()
            p.wait(timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            p.kill()

    def _run(self) -> None:
        period = 1.0 / self.cfg.fps
        next_t = time.monotonic()
        last_preview = 0.0
        blank = np.zeros((self.cfg.height, self.cfg.width, 3), np.uint8)
        if self.cfg.stale_after_s is not None:
            cv2.putText(blank, "LIVE - reconnecting", (24, self.cfg.height // 2),
                        cv2.FONT_HERSHEY_SIMPLEX, 1, (220, 220, 220), 2)
        while not self._stop.is_set():
            if self._proc is None or self._proc.poll() is not None:
                if self._proc is not None:
                    err = self._proc.stderr.read().decode("utf-8", "replace")[-300:]
                    self.last_error = err.strip()
                    self.restarts += 1
                    log.error("HLS encoder exited: %s", self.last_error)
                    time.sleep(1.0)
                self._proc = self._open()
                next_t = time.monotonic()
            with self._lock:
                frame = self._frame if self._frame is not None else blank
                if self.cfg.stale_after_s is not None and time.monotonic() - self._submitted > self.cfg.stale_after_s:
                    frame = blank
            try:
                self._proc.stdin.write(frame.tobytes())
                self.frames_out += 1
            except (BrokenPipeError, OSError):
                continue
            now = time.monotonic()
            if now - last_preview >= self.cfg.preview_every_s and frame is not blank:
                last_preview = now
                try:
                    write_jpeg_atomic(Path(self.cfg.out_dir) / "preview.jpg", frame)
                except OSError as e:
                    log.warning("preview write failed: %s", e)
            next_t += period
            delay = next_t - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            elif delay < -1.0:  # fell far behind (system stall): resync instead of bursting
                next_t = time.monotonic()
