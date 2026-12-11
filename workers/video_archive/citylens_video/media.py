"""GPU probing and ffmpeg/ffprobe helpers."""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path


def probe_gpu(min_free_mib: int) -> dict:
    """Reports the GPU as available only if nvidia-smi answers and enough VRAM is free,
    so an archive job never starts next to a process that already fills the GPU."""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return {"available": False, "reason": "nvidia-smi not found"}
    try:
        out = subprocess.run([exe, "--query-gpu=name,memory.total,memory.used",
                              "--format=csv,noheader,nounits"], capture_output=True, text=True,
                             timeout=10, check=True).stdout.strip().splitlines()
    except (OSError, subprocess.SubprocessError) as error:
        return {"available": False, "reason": f"nvidia-smi failed: {type(error).__name__}"}
    if not out:
        return {"available": False, "reason": "no GPU listed"}
    name, total, used = (part.strip() for part in out[0].split(",")[:3])
    free = int(float(total) - float(used))
    if free < min_free_mib:
        return {"available": False, "name": name, "total_mib": int(float(total)), "free_mib": free,
                "reason": f"only {free} MiB VRAM free (need {min_free_mib})"}
    return {"available": True, "name": name, "total_mib": int(float(total)), "free_mib": free}


@dataclass(frozen=True)
class VideoInfo:
    width: int
    height: int
    fps: float
    duration: float
    frames: int


def _rate(text: str | None) -> float:
    try:
        num, den = (float(v) for v in (text or "0/1").split("/"))
        return num / den if den else 0.0
    except ValueError:
        return 0.0


def probe(path: Path) -> VideoInfo:
    out = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format",
                          "-show_streams", "-select_streams", "v:0", str(path)],
                         capture_output=True, text=True, timeout=60, check=True).stdout
    data = json.loads(out)
    stream = data["streams"][0]
    fps = _rate(stream.get("avg_frame_rate")) or _rate(stream.get("r_frame_rate")) or 25.0
    duration = float(data["format"].get("duration") or stream.get("duration") or 0)
    frames = int(stream.get("nb_frames") or round(duration * fps))
    return VideoInfo(int(stream["width"]), int(stream["height"]), fps, duration, frames)


def normalize(source: Path, target: Path, max_side: int) -> None:
    """Any container/codec/orientation -> H.264 without audio. The aspect ratio and the full
    frame are kept (no crop); only frames larger than max_side are scaled down."""
    scale = (f"scale=w='min(iw,{max_side})':h='min(ih,{max_side})':"
             "force_original_aspect_ratio=decrease:force_divisible_by=2")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(source), "-map", "0:v:0", "-an",
                    "-vf", scale, "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                    "-pix_fmt", "yuv420p", str(target)], check=True, timeout=3600)


class Encoder:
    """Raw BGR frames -> browser-friendly MP4 (H.264, yuv420p, faststart)."""

    def __init__(self, path: Path, width: int, height: int, fps: float, nvenc: bool):
        codec = ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "23"] if nvenc else \
            ["-c:v", "libx264", "-preset", "fast", "-crf", "21"]
        self.process = subprocess.Popen(
            ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24",
             "-s", f"{width}x{height}", "-r", f"{fps:.6f}", "-i", "-", *codec,
             "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(path)],
            stdin=subprocess.PIPE)

    def write(self, frame) -> None:
        self.process.stdin.write(frame.tobytes())

    def close(self) -> None:
        self.process.stdin.close()
        if self.process.wait(timeout=600) != 0:
            raise RuntimeError("ffmpeg failed to encode the processed video")


def verify_playable(path: Path) -> None:
    subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-i", str(path), "-f", "null", "-"],
                   check=True, timeout=1800)
