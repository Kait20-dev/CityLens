"""Run a CityLens Engine under a bounded workload and record process and queue metrics."""

import argparse
import json
import os
import secrets
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit


def outage(value):
    try:
        start, length = map(float, value.split(":"))
        if start > 0 and length > 0:
            return start, length
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("Use START:DURATION with positive seconds")


def make_backend(config, window):
    cameras = {camera["id"]: camera for camera in config["cameras"]}
    worker = config["worker"]["id"]
    requests = Counter()
    lock = threading.Lock()
    started = time.monotonic()

    class TestBackend(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def reply(self, status, payload=None):
            key = urlsplit(self.path).path.removeprefix("/api/v1/")
            # Never record URLs, IDs, headers or message bodies in stress metrics.
            category = key if key.startswith("ingest/") else self.command
            with lock:
                requests[f"{category}:{status}"] += 1
            body = json.dumps(payload).encode() if payload is not None else b""
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def unavailable(self):
            if window and window[0] <= time.monotonic() - started < sum(window):
                self.reply(503)
                return True
            return False

        def do_GET(self):
            if self.unavailable():
                return
            parts = urlsplit(self.path).path.split("/")
            camera = cameras.get(unquote(parts[-2])) if len(parts) >= 2 else None
            if camera is None:
                self.reply(404)
                return
            self.reply(
                200,
                {
                    "camera": {"enabled": True, "worker_id": worker},
                    "zones": camera.get("zones", []),
                },
            )

        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            if length > 1024 * 1024:
                self.reply(413)
                return
            self.rfile.read(length)
            if not self.unavailable():
                self.reply(204)

    server = ThreadingHTTPServer(("127.0.0.1", 0), TestBackend)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    return server, thread, requests, lock


def process_metrics(pid):
    try:
        status = Path(f"/proc/{pid}/status").read_text()
        # comm can contain spaces and parentheses.
        values = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    except (FileNotFoundError, ProcessLookupError):
        return {}
    memory = {
        line.split(":", 1)[0]: int(line.split()[1]) * 1024
        for line in status.splitlines()
        if line.startswith(("VmRSS:", "VmHWM:"))
    }
    return {
        "rss_bytes": memory.get("VmRSS"),
        "peak_rss_bytes": memory.get("VmHWM"),
        "cpu_seconds": (int(values[11]) + int(values[12])) / os.sysconf("SC_CLK_TCK"),
    }


def gpu_metrics(pid):
    try:
        query = subprocess.run(
            [
                "nvidia-smi",
                "--query-compute-apps=pid,gpu_uuid,used_memory",
                "--format=csv,noheader,nounits",
            ],
            text=True,
            capture_output=True,
            check=False,
            timeout=3,
        )
        return (
            [
                {"uuid": gpu.strip(), "vram_mib": int(memory)}
                for process, gpu, memory in (
                    line.split(",") for line in query.stdout.splitlines()
                )
                if int(process) == pid and memory.strip().isdigit()
            ]
            if query.returncode == 0
            else None
        )
    except (ValueError, OSError, subprocess.TimeoutExpired):
        return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("engine", type=Path)
    parser.add_argument("config", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--seconds", type=float, default=60)
    parser.add_argument("--sample-seconds", type=float, default=1)
    parser.add_argument("--stop-grace-seconds", type=float, default=30)
    parser.add_argument("--cpu-list", help="Linux CPU affinity, e.g. 0,2-3")
    parser.add_argument(
        "--gpu", action="store_true", help="Sample process VRAM with nvidia-smi"
    )
    parser.add_argument(
        "--test-backend", action="store_true", help="Use a local synthetic Backend"
    )
    parser.add_argument(
        "--backend-outage",
        type=outage,
        metavar="START:DURATION",
        help="Return HTTP 503 for this interval using the synthetic Backend",
    )
    args = parser.parse_args()
    if not all(
        0 < value < float("inf")
        for value in (args.seconds, args.sample_seconds, args.stop_grace_seconds)
    ):
        parser.error("Durations must be positive and finite")
    if args.backend_outage and not args.test_backend:
        parser.error("--backend-outage requires --test-backend")
    if args.cpu_list and not shutil.which("taskset"):
        parser.error("--cpu-list requires taskset")
    config = json.loads(args.config.read_text())
    args.output.mkdir(parents=True, exist_ok=False)
    env = {**os.environ, "CITYLENS_QUEUE_DIAGNOSTICS": "1"}
    server = None
    summary = {}
    try:
        if args.test_backend:
            server, backend_thread, requests, lock = make_backend(
                config, args.backend_outage
            )
            env["CITYLENS_BACKEND_URL"] = f"http://127.0.0.1:{server.server_port}"
            env["CITYLENS_SERVICE_TOKEN"] = secrets.token_urlsafe(24)
        with tempfile.TemporaryDirectory(prefix="citylens-stress-") as work:
            path = Path(work) / "engine.json"
            path.write_text(json.dumps(config))
            command = [str(args.engine.resolve()), str(path)]
            if args.cpu_list:
                command = ["taskset", "-c", args.cpu_list, *command]
            with (
                (args.output / "engine.stdout.jsonl").open("x") as stdout,
                (args.output / "engine.stderr.log").open("x") as stderr,
                (args.output / "resources.jsonl").open("x") as resources,
                subprocess.Popen(
                    command, env=env, stdout=stdout, stderr=stderr
                ) as process,
            ):
                start = time.monotonic()
                stop_at = None
                forced = False
                try:
                    while process.poll() is None:
                        elapsed = time.monotonic() - start
                        sample = {
                            "elapsed_s": round(elapsed, 3),
                            **process_metrics(process.pid),
                        }
                        if args.gpu:
                            sample["gpu_processes"] = gpu_metrics(process.pid)
                        print(json.dumps(sample), file=resources, flush=True)
                        if elapsed >= args.seconds and stop_at is None:
                            process.send_signal(signal.SIGTERM)
                            stop_at = elapsed
                        if (
                            stop_at is not None
                            and elapsed - stop_at >= args.stop_grace_seconds
                        ):
                            process.kill()
                            forced = True
                            break
                        time.sleep(args.sample_seconds)
                finally:
                    if process.poll() is None:
                        process.terminate()
                        try:
                            process.wait(timeout=args.stop_grace_seconds)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait()
                summary.update(
                    return_code=process.returncode,
                    requested_stop=stop_at is not None,
                    forced_stop=forced,
                    duration_s=time.monotonic() - start,
                )
        lines = (args.output / "engine.stderr.log").read_text().splitlines()
        summary["queue_samples"] = [
            json.loads(line.removeprefix("citylens_queue "))
            for line in lines
            if line.startswith("citylens_queue ")
        ]
        if server:
            with lock:
                summary["test_backend_requests"] = dict(requests)
        (args.output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
        return 0 if summary["return_code"] == 0 else 1
    finally:
        if server:
            server.shutdown()
            server.server_close()
            backend_thread.join()


if __name__ == "__main__":
    raise SystemExit(main())
