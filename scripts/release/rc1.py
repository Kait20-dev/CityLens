"""Private LOCAL demonstration packaging and launch; no secrets or real media enter Git."""

import argparse
import hashlib
import json
import os
import secrets
import shlex
import shutil
import signal
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[2]
BUNDLE = ROOT / "dataset.local/rc1"
MEDIA = ROOT / "media.local"


def run(command, **kwargs):
    return subprocess.run(command, check=True, **kwargs)


def docker(args, **kwargs):
    return run(
        ["sg", "docker", "-c", shlex.join(["docker", *map(str, args)])], **kwargs
    )


def settings():
    return dict(
        line.split("=", 1)
        for line in (BUNDLE / "env.local").read_text().splitlines()
        if line and not line.startswith("#")
    )


def compose(*args):
    docker(
        [
            "compose",
            "-p",
            "citylens-rc1",
            "--env-file",
            BUNDLE / "env.local",
            "-f",
            ROOT / "compose.yaml",
            "-f",
            ROOT / "compose.rc1.yaml",
            *args,
        ],
        cwd=ROOT,
        env={**os.environ, **settings()},
    )


def api(path, body=None, method=None, allow=(200, 201, 202, 204)):
    env = settings()
    request = Request(
        "http://127.0.0.1:" + env["BACKEND_PORT"] + path,
        data=json.dumps(body).encode() if body is not None else None,
        method=method,
        headers={
            "Authorization": "Bearer " + env["CITYLENS_SERVICE_TOKEN"],
            "Content-Type": "application/json",
        },
    )
    try:
        response = urlopen(request, timeout=30)
    except HTTPError as error:
        response = error
    with response:
        payload = response.read()
        if response.code not in allow:
            raise RuntimeError(f"{method or 'GET'} {path}: HTTP {response.code}")
        return json.loads(payload) if payload else None


def ffmpeg(args):
    mounts = ["-v", f"{ROOT}:{ROOT}"]
    source = Path(args[args.index("-i") + 1]).resolve()
    if ROOT not in source.parents:
        mounts += ["-v", f"{source.parent}:{source.parent}:ro"]
    docker(
        [
            "run",
            "--rm",
            "--network",
            "none",
            "--user",
            f"{os.getuid()}:{os.getgid()}",
            *mounts,
            "citylens-intelligent-stress",
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            *args,
        ]
    )


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def encode(camera, source):
    folder = MEDIA / camera
    folder.mkdir(parents=True, exist_ok=True)
    ffmpeg(
        [
            "-i",
            source,
            "-an",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-preset",
            "ultrafast",
            "-crf",
            "21",
            "-g",
            "60",
            "-movflags",
            "+faststart",
            folder / "processed.tmp.mp4",
        ]
    )
    (folder / "processed.tmp.mp4").replace(folder / "processed.mp4")
    ffmpeg(
        [
            "-i",
            folder / "processed.mp4",
            "-c",
            "copy",
            "-hls_time",
            "2",
            "-hls_playlist_type",
            "vod",
            "-hls_segment_filename",
            folder / "part%03d.ts",
            folder / "index.m3u8",
        ]
    )


def package_runtime(sdk):
    runtime = BUNDLE / "runtime"
    (runtime / "engine").mkdir(parents=True, exist_ok=True)
    shutil.copy2(
        ROOT / "build/intelligent/engine/citylens_vision",
        runtime / "engine/citylens_vision",
    )
    shutil.copytree(
        sdk / "lib",
        runtime / "sdk/onnxruntime-linux-x64-1.22.0/lib",
        dirs_exist_ok=True,
        symlinks=True,
    )
    shutil.copy2(
        ROOT / "libs/citylens-coverage/target/release/citylens-coverage",
        runtime / "citylens-coverage",
    )
    shutil.copytree(
        ROOT / "libs/citylens-coverage/demo",
        runtime / "coverage-demo",
        dirs_exist_ok=True,
    )


def preflight():
    images = [
        "citylens-rc1-backend:local",
        "citylens-rc1-frontend:local",
        "citylens-vision-toolchain:latest",
        "citylens-intelligent-stress:latest",
    ]
    inventory = {
        "images": json.loads(
            docker(["image", "inspect", *images], capture_output=True, text=True).stdout
        ),
        "files": {},
    }
    required = [
        "models/yolox_tiny.onnx",
        "inputs/scene-02.mp4",
        "inputs/scene-07.mp4",
        "masks/scene-07.png",
        "runtime/engine/citylens_vision",
        "runtime/sdk/onnxruntime-linux-x64-1.22.0/lib/libonnxruntime.so.1",
        "runtime/citylens-coverage",
        "runtime/coverage-demo/data/index.json",
    ]
    for name in required:
        path = BUNDLE / name
        if not path.is_file():
            raise FileNotFoundError(f"Missing offline dependency: {name}")
    for path in BUNDLE.rglob("*"):
        if (
            path.is_file()
            and path.name
            not in (
                "env.local",
                "inventory.json",
                "offline-inventory.json",
                "coverage.pid",
            )
            and "logs" not in path.relative_to(BUNDLE).parts
        ):
            inventory["files"][str(path.relative_to(BUNDLE))] = hashlib.sha256(
                path.read_bytes()
            ).hexdigest()
    provenance = json.loads(
        (ROOT / "frontend/public/coverage/engine/provenance.json").read_text()
    )
    for name, digest in provenance["sha256"].items():
        assert (
            hashlib.sha256(
                (ROOT / "frontend/public/coverage/engine" / name).read_bytes()
            ).hexdigest()
            == digest
        )
    inventory["images"] = [
        {"tags": image["RepoTags"], "id": image["Id"], "bytes": image["Size"]}
        for image in inventory["images"]
    ]
    inventory["font"] = "Arial, sans-serif system fallback; no remote font resource"
    (BUNDLE / "offline-inventory.json").write_text(json.dumps(inventory, indent=2))
    print(
        f"Offline dependencies verified: {len(images)} Docker images, {len(inventory['files'])} local files, Coverage export SHA-256 verified"
    )


def prepare(model, sdk):
    BUNDLE.mkdir(parents=True, exist_ok=True)
    BUNDLE.chmod(0o700)
    if not (BUNDLE / "env.local").exists():
        env = {
            "CITYLENS_MODE": "LOCAL",
            "BACKEND_PORT": "18080",
            "FRONTEND_PORT": "15173",
            "CITYLENS_SERVICE_TOKEN": secrets.token_urlsafe(32),
            "CITYLENS_OPERATOR_PASSWORD": secrets.token_urlsafe(24),
            "CITYLENS_REPORT_PROVIDER": "deterministic",
            "CITYLENS_OFFLINE_SECS": "3600",
        }
        path = BUNDLE / "env.local"
        path.write_text("".join(f"{k}={v}\n" for k, v in env.items()))
        path.chmod(0o600)
    for name in ["models", "inputs", "masks", "geometry", "materials", "raw", "logs"]:
        (BUNDLE / name).mkdir(exist_ok=True)
    shutil.copy2(model, BUNDLE / "models/yolox_tiny.onnx")
    manifest = json.loads((ROOT / "dataset.local/manifest.json").read_text())
    plans = json.loads((ROOT / "dataset.local/accuracy/debug-plan.json").read_text())
    cameras = []
    for scene in manifest["scenes"]:
        n, cid = scene["id"], scene["camera_id"]
        camera = json.loads(json.dumps(plans[n - 1]["config"]))
        for key in [
            "max_frames",
            "trace_output",
            "debug_output",
            "recording_start_unix_ms",
        ]:
            camera.pop(key, None)
        camera.update(
            target_fps=5, adaptive_fps=False, realtime=True, analyze_visibility=True
        )
        camera["source"]["uri"] = str(Path(manifest["root"]) / scene["video"])
        for z in camera["zones"]:
            if z.get("mask_path"):
                src = Path(z["mask_path"])
                dst = BUNDLE / "masks" / f"scene-{n:02}.png"
                shutil.copy2(src, dst)
                z["mask_path"] = f"/bundle/masks/{dst.name}"
            if n == 2:
                z.pop(
                    "mask_path", None
                )  # Known incomplete semantic mask; no area/density claimed.
        if n in (2, 7):
            clip = BUNDLE / "inputs" / f"scene-{n:02}.mp4"
            if not clip.exists():
                ffmpeg(
                    [
                        "-ss",
                        "620" if n == 2 else "0",
                        "-i",
                        camera["source"]["uri"],
                        "-t",
                        "12",
                        "-an",
                        "-c:v",
                        "libx264",
                        "-preset",
                        "ultrafast",
                        "-crf",
                        "20",
                        clip,
                    ]
                )
            camera["source"]["uri"] = f"/bundle/inputs/{clip.name}"
            camera["debug_output"] = f"/bundle/raw/{cid}.mp4"
        zone = next(z for z in camera["zones"] if z["type"] == "polygon")
        if n == 2:
            geometry = json.loads(
                (
                    ROOT
                    / "dataset.local/calibration-data-recovery/release/scene-02/reference/backend-geometry.local.json"
                ).read_text()
            )
        elif n == 7:
            geometry = json.loads(
                (
                    ROOT
                    / "dataset.local/geometry-final/scene-07/reference/backend-geometry.local.json"
                ).read_text()
            )
            approved = json.loads(
                (
                    ROOT
                    / "dataset.local/geometry-final/scene-07/reference/camera-geometry.local.json"
                ).read_text()
            )
            assert (
                hashlib.sha256(
                    Path(approved["occupancy_mask"]).read_bytes()
                ).hexdigest()
                == approved["mask_sha256"]
            )
            shutil.copy2(approved["occupancy_mask"], BUNDLE / "masks/scene-07.png")
            camera["image_to_ground"] = approved["image_to_ground"]
        else:
            geometry = {
                "camera_id": cid,
                "zone_id": zone["id"],
                "timestamp": "2026-12-10T00:00:00Z",
                "space_type": "other",
                "polygon": zone["points"],
                "length_m": None,
                "width_m": None,
                "area_m2": None,
                "method": "unavailable",
                "version": 1,
                "data_quality": "unavailable",
                "confidence": None,
                "uncertainty": None,
                "counting_zone_ids": [
                    z["id"] for z in camera["zones"] if z["type"] == "line"
                ],
            }
        assert n in (2, 7) or all(
            geometry[k] is None for k in ["length_m", "width_m", "area_m2"]
        )
        (BUNDLE / "geometry" / f"{cid}.json").write_text(json.dumps(geometry, indent=2))
        cameras.append(camera)
    (BUNDLE / "cameras.local.json").write_text(json.dumps(cameras, indent=2))
    for n in (2, 7):
        cid = f"drivehack-{n:02}"
        encode(cid, ROOT / f"dataset.local/accuracy/debug-videos/scene-{n:02}.mp4")
    preview = ROOT / "dataset.local/geometry-final/scene-07/reference/grid-1m.jpg"
    shutil.copy2(preview, MEDIA / "drivehack-07/preview.jpg")
    shutil.copy2(
        ROOT / "dataset.local/geometry-final/scene-02/frame.jpg",
        MEDIA / "drivehack-02/preview.jpg",
    )
    for kind in ["glare", "blur", "occlusion"]:
        shutil.copy2(
            ROOT
            / f"dataset.local/geometry-final/visibility/scene-07/{kind}-overlay-metric.jpg",
            BUNDLE / "materials" / f"visibility-{kind}.jpg",
        )
    shutil.copy2(preview, BUNDLE / "materials/scene-07-grid-1m.jpg")
    shutil.copy2(
        ROOT / "dataset.local/intelligent/paired-final/comparison.json",
        BUNDLE / "materials/adaptive-fps.json",
    )
    inventory = {
        "synthetic_coverage_only": True,
        "real_sources": ["drivehack-02", "drivehack-07"],
        "metric_scope": {
            "drivehack-02": "partial length only",
            "drivehack-07": "experimental reference ROI L/W/S",
        },
        "files": {
            str(p.relative_to(BUNDLE)): digest(p)
            for p in BUNDLE.rglob("*")
            if p.is_file() and p.name != "env.local" and "logs" not in p.parts
        },
    }
    (BUNDLE / "inventory.json").write_text(json.dumps(inventory, indent=2))
    package_runtime(sdk)
    print(
        "Prepared private RC1 bundle; operator password is in dataset.local/rc1/env.local (not printed)"
    )


def start():
    compose("up", "-d", "--no-build", "--pull", "never")
    for _ in range(90):
        try:
            if api("/health")["status"] == "ok":
                break
        except OSError:
            time.sleep(1)
    else:
        raise RuntimeError("Backend did not become ready")
    pidfile = BUNDLE / "coverage.pid"
    if pidfile.exists():
        try:
            command = (
                Path(f"/proc/{int(pidfile.read_text())}/cmdline")
                .read_bytes()
                .split(b"\0")[0]
                .decode()
            )
        except FileNotFoundError:
            command = ""
        if command != str(BUNDLE / "runtime/citylens-coverage"):
            pidfile.unlink()
    if not pidfile.exists():
        log = (BUNDLE / "logs/coverage.log").open("a")
        process = subprocess.Popen(
            [
                str(BUNDLE / "runtime/citylens-coverage"),
                "serve",
                "--port",
                "18765",
                "--demo",
                str(BUNDLE / "runtime/coverage-demo"),
            ],
            stdout=log,
            stderr=log,
            start_new_session=True,
        )
        pidfile.write_text(str(process.pid))
    print(
        "LOCAL UI: http://127.0.0.1:15173 | Coverage fallback: http://127.0.0.1:18765"
    )


def replay():
    run_id = str(time.time_ns())
    raw_dir = BUNDLE / "raw" / run_id
    raw_dir.mkdir(parents=True)
    start_ms = int(time.time() * 1000) - 30000
    stamp = (
        datetime.fromtimestamp((start_ms - 1000) / 1000, UTC)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )
    cameras = json.loads((BUNDLE / "cameras.local.json").read_text())
    api(
        "/api/v1/workers",
        {"worker_id": "rc1-cpu", "execution_provider": "CPU", "inference_fps": None},
    )
    for c in cameras:
        cid = c["id"]
        api(
            "/api/v1/cameras",
            {
                "id": cid,
                "name": f"Organizer scene {cid[-2:]} (archive)",
                "source": c["source"],
                "worker_id": "rc1-cpu",
                "enabled": True,
                "target_fps": 5,
                "adaptive_fps": False,
                "location": None,
            },
            allow=(201, 409),
        )
        api(
            f"/api/v1/cameras/{cid}/zones",
            [{k: v for k, v in z.items() if k != "mask_path"} for z in c["zones"]],
            "PUT",
        )
        geometry = json.loads((BUNDLE / "geometry" / f"{cid}.json").read_text())
        previous = api(f"/api/v1/cameras/{cid}/zones/{geometry['zone_id']}/geometry")
        geometry.update(
            timestamp=stamp,
            version=(previous or {}).get("version", 0) + 1,
            worker_id="rc1-cpu",
        )
        compared = [
            "camera_id",
            "zone_id",
            "space_type",
            "polygon",
            "length_m",
            "width_m",
            "area_m2",
            "method",
            "data_quality",
            "confidence",
            "uncertainty",
            "counting_zone_ids",
        ]
        if previous is None or any(
            previous.get(k) != geometry.get(k) for k in compared
        ):
            api("/api/v1/ingest/geometry", geometry)
        c["recording_start_unix_ms"] = start_ms
        if c["id"] in ("drivehack-02", "drivehack-07"):
            c["debug_output"] = f"/bundle/raw/{run_id}/{c['id']}.mp4"
    config = {
        "worker": {
            "id": "rc1-cpu",
            "backend_url": "http://backend:8080",
            "heartbeat_seconds": 1,
        },
        "detector": {
            "model": "/bundle/models/yolox_tiny.onnx",
            "device": "cpu",
            "fallback_cpu": False,
            "threads": 2,
            "confidence": 0.25,
        },
        "cameras": [c for c in cameras if c["id"] in ("drivehack-02", "drivehack-07")],
    }
    (BUNDLE / "engine.local.json").write_text(json.dumps(config, indent=2))
    with (
        (BUNDLE / "logs/engine.stdout.json").open("w") as stdout,
        (BUNDLE / "logs/engine.log").open("w") as stderr,
    ):
        docker(
            [
                "run",
                "--rm",
                "--network",
                "citylens-rc1_default",
                "--user",
                f"{os.getuid()}:{os.getgid()}",
                "-e",
                "CITYLENS_SERVICE_TOKEN",
                "-v",
                f"{BUNDLE}:/bundle",
                "-v",
                f"{BUNDLE}/runtime:/build:ro",
                "-v",
                f"{BUNDLE}/runtime/sdk:/sdk:ro",
                "citylens-vision-toolchain",
                "/build/engine/citylens_vision",
                "/bundle/engine.local.json",
            ],
            env={
                **os.environ,
                "CITYLENS_SERVICE_TOKEN": settings()["CITYLENS_SERVICE_TOKEN"],
            },
            stdout=stdout,
            stderr=stderr,
            timeout=120,
        )
    for cid in ("drivehack-02", "drivehack-07"):
        encode(cid, raw_dir / f"{cid}.mp4")
    interval = {
        "interval_start": datetime.fromtimestamp((start_ms - 60000) / 1000, UTC)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z"),
        "interval_end": datetime.fromtimestamp((start_ms + 20000) / 1000, UTC)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z"),
    }
    (BUNDLE / "interval.json").write_text(json.dumps(interval, indent=2))
    print(
        "Replayed two real 12-second clips through C++ -> Backend; archive MP4/HLS updated"
    )


def report():
    job = api("/api/v1/reports", json.loads((BUNDLE / "interval.json").read_text()))
    for _ in range(60):
        result = api("/api/v1/reports/" + job["id"])
        if result["status"] == "completed":
            (BUNDLE / "materials/report.json").write_text(
                json.dumps(result, indent=2, ensure_ascii=False)
            )
            print("Deterministic report completed:", job["id"])
            return
        if result["status"] == "failed":
            raise RuntimeError("Report generation failed")
        time.sleep(1)
    raise RuntimeError("Report timeout")


def stop():
    pidfile = BUNDLE / "coverage.pid"
    if pidfile.exists():
        pid = int(pidfile.read_text())
        # Only terminate this exact standalone binary, never a reused PID.
        try:
            command = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")[0].decode()
            if command == str(BUNDLE / "runtime/citylens-coverage"):
                os.kill(pid, signal.SIGTERM)
        except FileNotFoundError:
            pass
        pidfile.unlink()
    compose("down")  # Keep LOCAL database for restart; never remove volumes here.


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        choices=["prepare", "start", "replay", "report", "stop", "status", "check"],
    )
    parser.add_argument(
        "--model", type=Path, default=Path("/tmp/citylens-vision/yolox_tiny.onnx")
    )
    parser.add_argument(
        "--sdk",
        type=Path,
        default=Path("/tmp/citylens-vision/onnxruntime-linux-x64-1.22.0"),
    )
    args = parser.parse_args()
    if args.command == "prepare":
        prepare(args.model, args.sdk)
    elif args.command == "start":
        start()
    elif args.command == "replay":
        replay()
    elif args.command == "report":
        report()
    elif args.command == "check":
        preflight()
    elif args.command == "stop":
        stop()
    else:
        compose("ps")
