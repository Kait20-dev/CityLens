"""Resolve a public Rutube live broadcast to its HLS media playlist.

Uses only the endpoint the official Rutube web player calls
(`/api/play/options/{id}/`). The worker never bypasses DRM, authorization or
geo/ACL limits: if the API reports a DRM token, a closed ACL, a non-live video or
no HLS live stream, resolution fails with SourceRefused and the worker stops.

The returned URLs carry short-lived signed tokens. They are secrets: never log,
store or publish them; use `redact()` for anything printed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import requests

API = "https://rutube.ru/api/play/options/{vid}/"
USER_AGENT = "CityLens-live-worker/1.0"
_ID_RE = re.compile(r"([0-9a-f]{32})")
_TIMEOUT_S = 10


class SourceRefused(RuntimeError):
    """The source is not a public live stream: do not retry, do not bypass."""


@dataclass(frozen=True)
class Variant:
    url: str
    width: int
    height: int
    bandwidth: int


@dataclass(frozen=True)
class LiveSource:
    video_id: str
    title: str
    author: str
    media_url: str
    width: int
    height: int


def video_id(embed_or_id: str) -> str:
    m = _ID_RE.search(embed_or_id)
    if not m:
        raise ValueError("Rutube video id (32 hex chars) not found in the source address")
    return m.group(1)


def redact(url: str) -> str:
    """Host only: path and query of Rutube stream URLs contain signed tokens."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}/<redacted>"


def check_options(opts: dict) -> None:
    """Raise SourceRefused unless the player options describe a public, DRM-free live stream."""
    acl = opts.get("acl_access") or {}
    if acl and not acl.get("allowed", False):
        raise SourceRefused(f"Rutube ACL denies access: {acl.get('err_code')}")
    if opts.get("drm_token"):
        raise SourceRefused("stream is DRM-protected; CityLens does not bypass DRM")
    if opts.get("stream_type") != "broadcast":
        raise SourceRefused(f"not a live broadcast (stream_type={opts.get('stream_type')!r})")
    hls = (opts.get("live_streams") or {}).get("hls") or []
    if not hls:
        raise SourceRefused("no HLS live stream offered by the player API")


def parse_master(text: str, base_url: str) -> list[Variant]:
    out: list[Variant] = []
    lines = [l.strip() for l in text.splitlines()]
    for i, line in enumerate(lines):
        if not line.startswith("#EXT-X-STREAM-INF:"):
            continue
        attrs = line.split(":", 1)[1]
        res = re.search(r"RESOLUTION=(\d+)x(\d+)", attrs)
        bw = re.search(r"BANDWIDTH=(\d+)", attrs)
        uri = next((l for l in lines[i + 1:] if l and not l.startswith("#")), None)
        if not uri:
            continue
        w, h = (int(res.group(1)), int(res.group(2))) if res else (0, 0)
        out.append(Variant(urljoin(base_url, uri), w, h, int(bw.group(1)) if bw else 0))
    return out


def pick_variant(variants: list[Variant], max_height: int) -> Variant:
    """Highest resolution not above max_height; the first of equal ones (player order)."""
    if not variants:
        raise SourceRefused("master playlist lists no video variants")
    fit = [v for v in variants if v.height <= max_height] or [min(variants, key=lambda v: v.height)]
    best = max(v.height for v in fit)
    return next(v for v in fit if v.height == best)


def resolve(source: str, max_height: int = 1080, session: requests.Session | None = None) -> LiveSource:
    """Fresh resolution on every (re)connect: signed URLs expire."""
    vid = video_id(source)
    s = session or requests.Session()
    headers = {"User-Agent": USER_AGENT}
    r = s.get(
        API.format(vid=vid),
        params={"no_404": "true", "referer": "https://rutube.ru"},
        headers=headers,
        timeout=_TIMEOUT_S,
    )
    if r.status_code in (401, 403, 451):
        raise SourceRefused(f"Rutube player API refused access (HTTP {r.status_code})")
    r.raise_for_status()
    opts = r.json()
    check_options(opts)
    master_url = opts["live_streams"]["hls"][0]["url"]
    m = s.get(master_url, headers=headers, timeout=_TIMEOUT_S)
    if m.status_code in (401, 403, 451):
        raise SourceRefused(f"HLS master playlist refused (HTTP {m.status_code})")
    m.raise_for_status()
    v = pick_variant(parse_master(m.text, master_url), max_height)
    author = (opts.get("author") or {}).get("name", "")
    return LiveSource(vid, opts.get("title", ""), author, v.url, v.width, v.height)
