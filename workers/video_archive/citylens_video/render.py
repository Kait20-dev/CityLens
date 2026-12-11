"""Processed video: the original frames with zones, control lines and tracked boxes."""

from __future__ import annotations

import bisect
from pathlib import Path
from typing import Callable

import cv2
import numpy as np

from .media import Encoder, VideoInfo

ZONE = (60, 200, 120)
LINE = (40, 170, 255)
BOX = {"person": (255, 200, 60)}
OTHER = (170, 170, 170)


def _overlay_static(frame: np.ndarray, layout: dict) -> None:
    h, w = frame.shape[:2]
    scale = np.array([w - 1, h - 1])
    shade = frame.copy()
    for zone in layout["zones"]:
        polygon = np.rint(np.array(zone["points"]) * scale).astype(np.int32)
        cv2.fillPoly(shade, [polygon], ZONE)
        cv2.polylines(frame, [polygon], True, ZONE, max(1, w // 640))
    cv2.addWeighted(shade, 0.18, frame, 0.82, 0, frame)
    for line in layout["lines"]:
        a = tuple(int(v) for v in np.rint(np.array(line["a"]) * scale))
        b = tuple(int(v) for v in np.rint(np.array(line["b"]) * scale))
        cv2.line(frame, a, b, LINE, max(2, w // 400), cv2.LINE_AA)


def _draw_tracks(frame: np.ndarray, record: dict) -> None:
    h, w = frame.shape[:2]
    thickness = max(1, w // 800)
    for track in record.get("tracks", []):
        x, y, bw, bh = track["bbox"]
        p1 = (int(x * w), int(y * h))
        p2 = (int((x + bw) * w), int((y + bh) * h))
        cv2.rectangle(frame, p1, p2, BOX.get(track.get("class"), OTHER), thickness)


def render(video: Path, info: VideoInfo, frames: list[dict], layout: dict, target: Path,
           preview: Path, nvenc: bool, progress: Callable[[float], None]) -> None:
    times = [float(f["time_s"]) for f in frames]
    capture = cv2.VideoCapture(str(video))
    if not capture.isOpened():
        raise RuntimeError("Cannot open the normalised video for rendering")
    encoder = Encoder(target, info.width, info.height, info.fps, nvenc)
    preview_at = info.duration / 2
    index, written = 0, False
    try:
        while True:
            ok, frame = capture.read()
            if not ok:
                break
            if frame.shape[1] != info.width or frame.shape[0] != info.height:
                frame = cv2.resize(frame, (info.width, info.height))
            t = capture.get(cv2.CAP_PROP_POS_MSEC) / 1000.0
            nearest = bisect.bisect_right(times, t + 1e-3) - 1  # last processed frame so far
            _overlay_static(frame, layout)
            if nearest >= 0 and t - times[nearest] < 0.5:
                _draw_tracks(frame, frames[nearest])
            encoder.write(frame)
            if not written and t >= preview_at:
                cv2.imwrite(str(preview), frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
                written = True
            index += 1
            if index % 100 == 0:
                progress(min(0.99, t / max(info.duration, 1e-3)))
    finally:
        capture.release()
        encoder.close()
    if not written:
        raise RuntimeError("The video has no decodable frames")
