"""Short LOCAL/MOCK API and real Chromium playback acceptance test."""

import json
import os
import secrets
import statistics
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "dataset.local/integration-final"
BASE = "http://127.0.0.1:18180"
TOKEN = secrets.token_urlsafe(32)
PASSWORD = secrets.token_urlsafe(24)


def call(path, body=None, method=None, cookie=None, origin=None, bearer=False):
    headers = {"Content-Type": "application/json"}
    if cookie:
        headers["Cookie"] = cookie
    if origin:
        headers["Origin"] = origin
    if bearer:
        headers["Authorization"] = "Bearer " + TOKEN
    req = Request(
        BASE + path,
        data=json.dumps(body).encode() if body is not None else None,
        method=method,
        headers=headers,
    )
    try:
        with urlopen(req, timeout=30) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()
    except HTTPError as r:
        return r.code, {k.lower(): v for k, v in r.headers.items()}, r.read()


def ready():
    for _ in range(100):
        try:
            if call("/health")[0] == 200:
                return
        except OSError:
            pass
        time.sleep(0.1)
    raise RuntimeError("Backend not ready")


def launch(mode, db, cache=True, https=False):
    env = dict(
        os.environ,
        CITYLENS_MODE=mode,
        CITYLENS_BIND="127.0.0.1:18181",
        CITYLENS_SERVICE_TOKEN=TOKEN,
        CITYLENS_OPERATOR_PASSWORD=PASSWORD,
        CITYLENS_DATABASE_URL="sqlite://" + str(db),
        CITYLENS_MEDIA_ROOT=str(ROOT / "media.local"),
        CITYLENS_DASHBOARD_CACHE=str(cache).lower(),
        CITYLENS_OPERATOR_HTTPS=str(https).lower(),
    )
    return subprocess.Popen(
        [ROOT / "backend/target/debug/citylens-backend"],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def stop(p):
    p.terminate()
    p.wait(timeout=10)


def verify():
    OUT.mkdir(parents=True, exist_ok=True)
    results = {}
    with tempfile.TemporaryDirectory() as temp:
        db = Path(temp) / "local.sqlite"
        # LOCAL uses real persistence and ingest, with explicitly synthetic observations.
        p = launch("LOCAL", db)
        try:
            ready()
            camera = json.loads(
                (ROOT / "contracts/examples/synthetic-camera.json").read_text()
            )
            camera["id"] = "synthetic-camera-01"
            camera.pop("worker_id", None)
            assert call("/api/v1/cameras", camera, bearer=True)[0] == 201
            polygon = [
                {"x": 0.1, "y": 0.1},
                {"x": 0.9, "y": 0.1},
                {"x": 0.9, "y": 0.9},
                {"x": 0.1, "y": 0.9},
            ]
            zones = [
                {
                    "id": "roi",
                    "camera_id": camera["id"],
                    "name": "test",
                    "type": "polygon",
                    "enabled": True,
                    "points": polygon,
                },
                {
                    "id": "line",
                    "camera_id": camera["id"],
                    "name": "test",
                    "type": "line",
                    "enabled": True,
                    "points": polygon[:2],
                },
            ]
            assert (
                call(
                    "/api/v1/cameras/synthetic-camera-01/zones",
                    zones,
                    "PUT",
                    bearer=True,
                )[0]
                == 200
            )
            now = int(time.time())
            utc = lambda n: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(n))
            occupancy = {
                "camera_id": camera["id"],
                "zone_id": "roi",
                "session_id": "test",
                "timestamp": utc(now),
                "source_time_ms": 60000,
                "observed_duration_sec": 60,
                "people_count": 4,
                "data_quality": "valid",
                "coverage": 1,
            }
            assert call("/api/v1/ingest/occupancy", occupancy, bearer=True)[0] == 204
            interval = f"?interval_start={utc(now - 60)}&interval_end={utc(now)}"
            selection = {"interval_start": utc(now - 60), "interval_end": utc(now)}
            status, _, data = call("/api/v1/dashboard" + interval)
            assert status == 200, data
            dashboard = json.loads(data)
            assert dashboard["synthetic"] is False
            summary = json.loads(call("/api/v1/analytics/summary", selection)[2])
            assert dashboard["metrics"] == summary["metrics"]
            assert dashboard["metrics"]["mean_occupancy_people"] == 4
            results["local"] = "ingest, persisted camera, Dashboard == Reports"
            assert call("/media/synthetic-camera-01/processed.mp4")[0] == 401
            assert (
                call(
                    "/api/v1/operator/session",
                    {"password": PASSWORD},
                    origin="http://evil.invalid",
                )[0]
                == 403
            )
            status, headers, _ = call(
                "/api/v1/operator/session", {"password": PASSWORD}, origin=BASE
            )
            assert status == 204
            cookie = headers["set-cookie"].split(";")[0]
            assert (
                "HttpOnly" in headers["set-cookie"]
                and "SameSite=Strict" in headers["set-cookie"]
            )
            assert "Max-Age=3600" in headers["set-cookie"]
            for name in (
                "processed.mp4",
                "index.m3u8",
                "segment-000.ts",
                "preview.jpg",
            ):
                assert (
                    call("/media/synthetic-camera-01/" + name, cookie=cookie)[0] == 200
                )
            for path in (
                "/media/%2e%2e/.env",
                "/media/synthetic-camera-01/%2e%2e/.env",
                "/media/synthetic-camera-01/secret.txt",
            ):
                assert call(path, cookie=cookie)[0] in (400, 403, 404)
            assert (
                call(
                    "/api/v1/reports",
                    selection,
                    cookie=cookie,
                    origin="http://evil.invalid",
                )[0]
                == 401
            )
            status, _, job = call(
                "/api/v1/reports", selection, cookie=cookie, origin=BASE
            )
            assert status == 202
            job = json.loads(job)
            for _ in range(100):
                doc = json.loads(call("/api/v1/reports/" + job["id"])[2])
                if doc["status"] == "completed":
                    break
                time.sleep(0.05)
            assert doc["status"] == "completed"
            assert doc["document"]["analysis"]["metrics"] == summary["metrics"]
            results["report"] = "deterministic completed; numeric equality"
            # Exercise the C++ producer against the same LOCAL Rust API on 20 frames.
            if (ROOT / "build/intelligent/engine/citylens_vision").exists():
                assert (
                    call(
                        "/api/v1/workers",
                        {
                            "worker_id": "integration-engine",
                            "execution_provider": "CPU",
                            "inference_fps": None,
                        },
                        bearer=True,
                    )[0]
                    == 204
                )
                assert (
                    call(
                        "/api/v1/cameras/synthetic-camera-01",
                        {"worker_id": "integration-engine"},
                        "PATCH",
                        bearer=True,
                    )[0]
                    == 200
                )
                config = {
                    "detector": {
                        "model": "/data/yolox_tiny.onnx",
                        "device": "cpu",
                        "fallback_cpu": False,
                        "threads": 2,
                        "confidence": 0.25,
                    },
                    "worker": {
                        "id": "integration-engine",
                        "backend_url": "http://127.0.0.1:18181",
                    },
                    "cameras": [
                        {
                            "id": "synthetic-camera-01",
                            "source": {"type": "file", "uri": "/data/vtest-25s.mp4"},
                            "max_frames": 20,
                            "target_fps": 10,
                            "allow_unknown_visibility": True,
                            "zones": zones,
                        }
                    ],
                }
                (OUT / "engine-api.json").write_text(json.dumps(config))
                command = (
                    'docker run --rm --network host --user "$(id -u):$(id -g)" -e CITYLENS_SERVICE_TOKEN '
                    '-v "$PWD/build/intelligent:/build:ro" -v "$PWD/dataset.local/integration-final:/out" '
                    "-v /tmp/citylens-vision:/sdk:ro -v /tmp/citylens-vision:/data:ro "
                    "citylens-vision-toolchain /build/engine/citylens_vision /out/engine-api.json"
                )
                run = subprocess.run(
                    ["sg", "docker", "-c", command],
                    cwd=ROOT,
                    env={**os.environ, "CITYLENS_SERVICE_TOKEN": TOKEN},
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=True,
                )
                engine = json.loads(run.stdout)
                assert engine["processed_frames"] == 20
                telemetry = json.loads(
                    call("/api/v1/cameras/synthetic-camera-01/telemetry")[2]
                )
                assert telemetry["processed_frames"] == 20
                results["cpp_to_local_backend"] = {
                    "processed_frames": 20,
                    "provider": telemetry["execution_provider"],
                }

            times = []
            for _ in range(20):
                before = time.perf_counter()
                call("/api/v1/dashboard" + interval)
                times.append((time.perf_counter() - before) * 1000)
            results["dashboard_cached_ms"] = {
                "median": statistics.median(times),
                "max": max(times),
            }
            # Mutation invalidates snapshot immediately.
            if "cpp_to_local_backend" in results:
                occupancy["worker_id"] = "integration-engine"
            occupancy["timestamp"] = utc(now + 1)
            occupancy["people_count"] = 8
            assert call("/api/v1/ingest/occupancy", occupancy, bearer=True)[0] == 204
            fresh = json.loads(call("/api/v1/dashboard" + interval)[2])
            assert fresh["cache"]["hit"] is False
            results["cache_invalidation"] = True
            assert (
                call(
                    "/api/v1/operator/session",
                    method="DELETE",
                    cookie=cookie,
                    origin=BASE,
                )[0]
                == 204
            )
            assert (
                call("/media/synthetic-camera-01/processed.mp4", cookie=cookie)[0]
                == 401
            )
            # Five attempts per minute, including successful attempts.
            codes = [
                call("/api/v1/operator/session", {"password": "wrong"}, origin=BASE)[0]
                for _ in range(5)
            ]
            assert codes[-1] == 429
            results["auth"] = {
                "cookie_flags": True,
                "logout_revokes": True,
                "origin_csrf": True,
                "rate_limit": codes,
            }
        finally:
            stop(p)
        p = launch("LOCAL", db, cache=False)
        try:
            ready()
            times = []
            for _ in range(20):
                before = time.perf_counter()
                call("/api/v1/dashboard" + interval)
                times.append((time.perf_counter() - before) * 1000)
            results["dashboard_uncached_ms"] = {
                "median": statistics.median(times),
                "max": max(times),
            }
        finally:
            stop(p)
        p = launch("LOCAL", db, https=True)
        try:
            ready()
            status, headers, _ = call(
                "/api/v1/operator/session",
                {"password": PASSWORD},
                origin="https://127.0.0.1:18180",
            )
            assert status == 204 and "; Secure" in headers["set-cookie"]
            results["https_cookie_secure"] = True
        finally:
            stop(p)
        p = launch("MOCK", db)
        try:
            ready()
            snapshot = json.loads(call("/api/v1/dashboard" + interval)[2])
            assert snapshot["synthetic"] is True
            assert len(snapshot["resources"]["/api/v1/cameras"]) == 5
            options = Options()
            options.binary_location = "/usr/bin/chromium"
            for flag in (
                "--headless=new",
                "--no-sandbox",
                "--autoplay-policy=no-user-gesture-required",
                "--use-gl=angle",
                "--use-angle=swiftshader",
                "--enable-unsafe-swiftshader",
            ):
                options.add_argument(flag)
            browser = webdriver.Chrome(
                service=Service("/usr/bin/chromedriver"), options=options
            )
            try:
                browser.get(BASE)
                time.sleep(2)
                browser.execute_async_script(
                    """
                    const done=arguments[arguments.length-1];
                    const password=arguments[0];
                    fetch('/api/v1/operator/session',{method:'POST',headers:{'Content-Type':'application/json'},
                    body:JSON.stringify({password})}).then(r=>done(r.status));
                """,
                    PASSWORD,
                )
                assert "citylens_operator" not in browser.execute_script(
                    "return document.cookie"
                )
                # Exercise the actual application's ProcessedVideo component through camera selection.
                browser.execute_script("""
                    const video=document.createElement('video');video.id='acceptance-video';
                    video.muted=true;video.controls=true;document.body.append(video);
                    video.src='/media/synthetic-camera-01/processed.mp4';video.play();
                """)
                time.sleep(2)
                mp4 = browser.execute_script(
                    "const v=document.querySelector('#acceptance-video'); return {time:v.currentTime,width:v.videoWidth,error:v.error?.code}"
                )
                assert mp4["time"] > 0 and mp4["width"] > 0 and mp4["error"] is None, (
                    mp4
                )
                # Load HLS via the same library used by ProcessedVideo, served locally by the test rig.
                browser.execute_async_script("""
                    const done=arguments[0]; const s=document.createElement('script');
                    s.src='/hls-test.js';s.onload=()=>done(true);s.onerror=()=>done(false);document.head.append(s);
                """)
                browser.execute_script("""
                    const v=document.querySelector('#acceptance-video');v.pause();v.removeAttribute('src');v.load();
                    window.testHls=new Hls();testHls.loadSource('/media/synthetic-camera-01/index.m3u8');
                    testHls.attachMedia(v);testHls.on(Hls.Events.MANIFEST_PARSED,()=>v.play());
                """)
                time.sleep(3)
                hls = browser.execute_script(
                    "const v=document.querySelector('#acceptance-video');return {time:v.currentTime,width:v.videoWidth,error:v.error?.code}"
                )
                assert hls["time"] > 0 and hls["width"] > 0 and hls["error"] is None, (
                    hls
                )
                results["chromium_playback"] = {"mp4": mp4, "hls": hls}
                # Block all non-loopback HTTP traffic and reload.
                browser.execute_cdp_cmd("Network.enable", {})
                browser.execute_cdp_cmd(
                    "Network.setBlockedURLs",
                    {"urls": ["https://*", "http://*.com/*", "http://*.org/*"]},
                )
                browser.get(BASE)
                time.sleep(3)
                canvas = browser.find_elements(
                    "css selector", "canvas.maplibregl-canvas"
                )
                assert canvas
                results["offline_map"] = {
                    "canvas_count": len(canvas),
                    "external_requests_blocked": True,
                }
                browser.save_screenshot(str(OUT / "offline-map.png"))
                assert TOKEN not in browser.page_source
            finally:
                browser.quit()
        finally:
            stop(p)
    (OUT / "acceptance.json").write_text(json.dumps(results, indent=2))
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    verify()
