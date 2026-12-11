"""Backend client for the archive worker (standard library only, streaming file transfer)."""

from __future__ import annotations

import json
import shutil
import urllib.error
import urllib.request
from pathlib import Path


class LeaseLost(RuntimeError):
    """The Backend no longer assigns this job to the worker: stop without reporting."""


class Backend:
    def __init__(self, base_url: str, token: str, worker_id: str, timeout: float = 60.0):
        if not base_url.startswith(("http://", "https://")):
            raise ValueError("Backend URL must be http(s)")
        self.base = base_url.rstrip("/")
        self.token = token
        self.worker_id = worker_id
        self.timeout = timeout

    def _open(self, method: str, path: str, data=None, headers: dict | None = None,
              timeout: float | None = None):
        request = urllib.request.Request(self.base + path, data=data, method=method)
        request.add_header("Authorization", f"Bearer {self.token}")
        request.add_header("X-CityLens-Worker", self.worker_id)
        for key, value in (headers or {}).items():
            request.add_header(key, value)
        return urllib.request.urlopen(request, timeout=timeout or self.timeout)

    def _json(self, method: str, path: str, body: dict) -> tuple[int, dict | None]:
        data = json.dumps(body).encode()
        try:
            with self._open(method, path, data, {"Content-Type": "application/json"}) as response:
                raw = response.read()
                return response.status, json.loads(raw) if raw else None
        except urllib.error.HTTPError as error:
            if error.code == 409 and "/worker/jobs/" in path:
                raise LeaseLost(error.read().decode(errors="replace")) from error
            raise RuntimeError(f"Backend {path} -> HTTP {error.code}") from error

    def heartbeat(self, gpu: dict, engine: str) -> None:
        self._json("POST", "/api/v1/videos/worker/heartbeat", {
            "worker_id": self.worker_id, "gpu_available": bool(gpu["available"]),
            "gpu_name": gpu.get("name"), "engine": engine,
            "detail": {k: gpu.get(k) for k in ("free_mib", "total_mib", "reason")},
        })

    def claim(self) -> dict | None:
        try:
            status, job = self._json("POST", "/api/v1/videos/worker/claim",
                                     {"worker_id": self.worker_id})
        except RuntimeError as error:
            if "HTTP 409" in str(error):  # heartbeat expired or GPU marked unavailable
                return None
            raise
        return job if status == 200 else None

    def progress(self, job_id: str, stage: str, value: float) -> None:
        self._json("POST", f"/api/v1/videos/worker/jobs/{job_id}/progress",
                   {"worker_id": self.worker_id, "stage": stage, "progress": round(value, 4)})

    def download(self, path: str, target: Path) -> None:
        temp = target.with_suffix(target.suffix + ".part")
        try:
            with self._open("GET", path, timeout=600) as response, temp.open("wb") as out:
                shutil.copyfileobj(response, out, 1024 * 1024)
        except urllib.error.HTTPError as error:
            temp.unlink(missing_ok=True)
            if error.code == 409:
                raise LeaseLost(path) from error
            raise RuntimeError(f"Download {path} -> HTTP {error.code}") from error
        temp.replace(target)

    def upload(self, job_id: str, name: str, source: Path) -> None:
        size = source.stat().st_size
        with source.open("rb") as handle:
            try:
                with self._open("PUT", f"/api/v1/videos/worker/jobs/{job_id}/files/{name}", handle,
                                {"Content-Length": str(size),
                                 "Content-Type": "application/octet-stream"}, timeout=1800):
                    pass
            except urllib.error.HTTPError as error:
                if error.code == 409:
                    raise LeaseLost(name) from error
                raise RuntimeError(f"Upload {name} -> HTTP {error.code}") from error

    def complete(self, job_id: str, analysis: dict, layout: dict, provenance: dict) -> dict | None:
        return self._json("POST", f"/api/v1/videos/worker/jobs/{job_id}/complete", {
            "worker_id": self.worker_id, "analysis": analysis, "layout": layout,
            "provenance": provenance})[1]

    def fail(self, job_id: str, error: str, retryable: bool) -> None:
        self._json("POST", f"/api/v1/videos/worker/jobs/{job_id}/fail",
                   {"worker_id": self.worker_id, "error": error[:500], "retryable": retryable})
