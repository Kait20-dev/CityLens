"""CityLens REST client (contracts/openapi.yaml) with a bounded background send queue.

Inference never waits for the network: payloads go to a bounded queue, a sender
thread posts them with retries. When the backend is down the queue keeps the newest
items and counts what it had to drop. Events keep their `event_id`, so a resend after
a timeout is idempotent on the backend (exact repeat -> 204).
"""

from __future__ import annotations

import logging
from pathlib import Path
import json
import sqlite3
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone

import requests

log = logging.getLogger(__name__)

_TIMEOUT_S = 5


def utc_iso(epoch_s: float) -> str:
    """RFC 3339 UTC with milliseconds and a literal Z, as the schemas require."""
    dt = datetime.fromtimestamp(epoch_s, tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


@dataclass
class BackendStats:
    sent: int = 0
    failed: int = 0
    dropped: int = 0
    rejected: int = 0
    last_error: str = ""
    by_path: dict = field(default_factory=dict)


class BackendClient:
    def __init__(self, base_url: str | None, token: str | None, max_queue: int = 5000,
                 event_spool: Path | None = None):
        self.base = base_url.rstrip("/") if base_url else None
        self.enabled = bool(self.base)
        self._session = requests.Session()
        if token:
            self._session.headers["Authorization"] = f"Bearer {token}"
        self._session.headers["Content-Type"] = "application/json"
        self._queue: deque[tuple[str, str, dict | list]] = deque()
        self._max = max_queue
        self._cond = threading.Condition()
        self._stop = threading.Event()
        self.stats = BackendStats()
        self._thread = threading.Thread(target=self._run, name="backend-sender", daemon=True)
        self._events = None
        if self.enabled and event_spool is not None:
            event_spool.parent.mkdir(parents=True, exist_ok=True)
            self._events = sqlite3.connect(event_spool, check_same_thread=False)
            self._events.execute('PRAGMA journal_mode=WAL')
            self._events.execute('PRAGMA synchronous=FULL')
            self._events.execute('CREATE TABLE IF NOT EXISTS events (id TEXT PRIMARY KEY, path TEXT NOT NULL, body TEXT NOT NULL)')
            self._events.commit()

    # ---- synchronous setup calls --------------------------------------------------
    def request(self, method: str, path: str, body=None) -> requests.Response:
        return self._session.request(method, f"{self.base}{path}", json=body, timeout=_TIMEOUT_S)

    def setup(self, worker: dict, camera: dict, zones: list[dict]) -> None:
        """Register the worker, create or update the camera, replace its zones."""
        if not self.enabled:
            return
        self._check(self.request("POST", "/workers", worker), "register worker")
        r = self.request("GET", f"/cameras/{camera['id']}")
        if r.status_code == 404:
            self._check(self.request("POST", "/cameras", camera), "create camera")
        else:
            self._check(r, "read camera")
            patch = {k: camera[k] for k in ("name", "enabled", "target_fps", "adaptive_fps", "worker_id")}
            self._check(self.request("PATCH", f"/cameras/{camera['id']}", patch), "update camera")
        self._check(self.request("PUT", f"/cameras/{camera['id']}/zones", zones), "replace zones")

    @staticmethod
    def _check(r: requests.Response, what: str) -> None:
        if r.status_code >= 400:
            raise RuntimeError(f"backend {what}: HTTP {r.status_code} {r.text[:300]}")

    # ---- asynchronous ingest ------------------------------------------------------
    def start(self) -> None:
        if self.enabled:
            self._thread.start()

    def post(self, path: str, body: dict | list) -> None:
        if not self.enabled:
            return
        with self._cond:
            if path == '/ingest/events' and self._events is not None:
                for event in body if isinstance(body, list) else [body]:
                    self._events.execute('INSERT OR IGNORE INTO events VALUES(?,?,?)',
                                         (event['event_id'], path, json.dumps(event)))
                self._events.commit()
                self._cond.notify()
                return
            if len(self._queue) >= self._max:
                self._queue.popleft()
                self.stats.dropped += 1
            self._queue.append(("POST", path, body))
            self._cond.notify()

    def pending(self) -> int:
        with self._cond:
            events = self._events.execute('SELECT COUNT(*) FROM events').fetchone()[0] if self._events else 0
            return len(self._queue) + events

    def stop(self, flush_s: float = 5.0) -> None:
        deadline = time.monotonic() + flush_s
        while self.pending() and time.monotonic() < deadline and self._thread.is_alive():
            time.sleep(0.1)
        self._stop.set()
        with self._cond:
            self._cond.notify_all()
        if self._thread.is_alive():
            self._thread.join(timeout=5)
        if self._events is not None and not self._thread.is_alive():
            self._events.close()

    def _run(self) -> None:
        backoff = 0.5
        while not self._stop.is_set():
            with self._cond:
                while not self._queue and not self._stop.is_set() and not self._has_events():
                    self._cond.wait(1.0)
                if self._stop.is_set():
                    return
                event = self._events.execute('SELECT id,path,body FROM events ORDER BY rowid LIMIT 1').fetchone() if self._events else None
                item = ('POST', event[1], json.loads(event[2])) if event else self._queue[0]
            method, path, body = item
            try:
                r = self.request(method, path, body)
                code = r.status_code
            except requests.RequestException as e:
                code, self.stats.last_error = None, f"{path}: {type(e).__name__}"
            if code is not None and code < 500 and code != 429:  # done: accepted or never acceptable
                with self._cond:
                    if event:
                        self._events.execute('DELETE FROM events WHERE id=?', (event[0],))
                        self._events.commit()
                    elif self._queue and self._queue[0] is item:
                        self._queue.popleft()
                key = path.split("/")[1] if path.startswith("/") else path
                self.stats.by_path[key] = self.stats.by_path.get(key, 0) + 1
                if code < 400:
                    self.stats.sent += 1
                else:  # client error: payload will never be accepted, do not retry
                    self.stats.rejected += 1
                    self.stats.last_error = f"{path}: HTTP {code} {r.text[:200]}"
                    log.warning("backend rejected %s: HTTP %s %s", path, code, r.text[:200])
                backoff = 0.5
                continue
            self.stats.failed += 1
            if code is not None:
                self.stats.last_error = f"{path}: HTTP {code}"
            self._stop.wait(backoff)
            backoff = min(backoff * 2, 15.0)

    def _has_events(self) -> bool:
        return bool(self._events and self._events.execute('SELECT 1 FROM events LIMIT 1').fetchone())
