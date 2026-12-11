"""Unit tests without network, GPU or model weights.

    python -m pytest -q workers/live_stream/tests
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pytest
from jsonschema import Draft202012Validator
from referencing import Registry, Resource

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(HERE.parent))

from citylens_live import hls, payloads, rutube  # noqa: E402
from citylens_live.backend import BackendClient, utc_iso  # noqa: E402
from citylens_live.gpu import executed_provider  # noqa: E402
from citylens_live.capture import CaptureConfig, build_command as capture_cmd  # noqa: E402
from citylens_live.visibility import LiveVisibility, signal_lost  # noqa: E402
from citylens_live.worker import observed_increment  # noqa: E402

SCHEMAS = ROOT / "contracts" / "schemas"
SCENE = json.loads((HERE.parent / "configs" / "scene_rutube_live_01.json").read_text(encoding="utf-8"))
CONFIG = json.loads((HERE.parent / "configs" / "rutube-live-01.example.json").read_text(encoding="utf-8"))


def validator(name: str) -> Draft202012Validator:
    resources = []
    for p in SCHEMAS.glob("*.schema.json"):
        doc = json.loads(p.read_text(encoding="utf-8"))
        res = Resource.from_contents(doc)
        resources.append((p.name, res))
        if "$id" in doc:
            resources.append((doc["$id"], res))
    schema = json.loads((SCHEMAS / f"{name}.schema.json").read_text(encoding="utf-8"))
    return Draft202012Validator(schema, registry=Registry().with_resources(resources))


def assert_valid(name: str, doc: dict) -> None:
    errors = sorted(validator(name).iter_errors(doc), key=str)
    assert not errors, [e.message for e in errors]


VIS = {"status": "degraded", "coverage": 0.8, "issues": ["low_light"],
       "blind_zones": [[{"x": 0.1, "y": 0.1}, {"x": 0.2, "y": 0.1}, {"x": 0.2, "y": 0.2}]]}


def test_events_survive_regular_queue_overflow_and_restart(tmp_path):
    spool = tmp_path / 'events.sqlite3'
    client = BackendClient('http://127.0.0.1:1', 'test', max_queue=1, event_spool=spool)
    client.post('/ingest/telemetry', {'sequence': 1})
    client.post('/ingest/events', {'event_id': 'event-1'})
    client.post('/ingest/telemetry', {'sequence': 2})
    assert client.stats.dropped == 1
    assert client.pending() == 2
    client.stop(flush_s=0)
    restarted = BackendClient('http://127.0.0.1:1', 'test', max_queue=1, event_spool=spool)
    assert restarted.pending() == 1
    assert restarted._events.execute('SELECT id FROM events').fetchone()[0] == 'event-1'
    restarted.stop(flush_s=0)


def test_gpu_provider_requires_execution_proof():
    class Session:
        cuda_proof = None
        def get_providers(self): return ['CUDAExecutionProvider', 'CPUExecutionProvider']
    class Detector:
        session = Session()
    with pytest.raises(RuntimeError, match='verified GPU'):
        executed_provider(Detector(), 'cuda')
    Detector.session.cuda_proof = {'CUDAExecutionProvider': 2}
    assert executed_provider(Detector(), 'cuda') == 'CUDA'


def test_tensorrt_provider_rejects_cpu_compute(tmp_path):
    profile = tmp_path / 'profile.json'
    class Session:
        def end_profiling(self): return str(profile)
    class Detector:
        session = Session()
    profile.write_text(json.dumps([
        {'cat': 'Node', 'args': {'provider': 'CUDAExecutionProvider', 'op_name': 'Conv', 'output_size': 4096}},
        {'cat': 'Node', 'args': {'provider': 'CPUExecutionProvider', 'op_name': 'MatMul', 'output_size': 8192}},
    ]))
    with pytest.raises(RuntimeError, match='GPU compute'):
        executed_provider(Detector(), 'tensorrt')


def test_observation_duration_does_not_count_signal_gap():
    assert observed_increment(None, 10.0, 10) == pytest.approx(0.1)
    assert observed_increment(10.0, 10.1, 10) == pytest.approx(0.1)
    assert observed_increment(10.1, 20.1, 10) == pytest.approx(0.1)


# ---- Rutube ------------------------------------------------------------------------------
def test_video_id_from_embed_url():
    assert rutube.video_id("https://rutube.ru/play/embed/a996e6508b2ff81cd523dae2d14f7bf6") == \
        "a996e6508b2ff81cd523dae2d14f7bf6"
    with pytest.raises(ValueError):
        rutube.video_id("https://rutube.ru/play/embed/xyz")


LIVE_OPTS = {"stream_type": "broadcast", "drm_token": None, "acl_access": {"allowed": True},
             "live_streams": {"hls": [{"url": "https://example.invalid/live/index.m3u8?t=secret"}]}}


def test_public_live_stream_is_accepted():
    rutube.check_options(LIVE_OPTS)


@pytest.mark.parametrize("patch, reason", [
    ({"drm_token": "abc"}, "DRM"),
    ({"acl_access": {"allowed": False, "err_code": 403}}, "ACL"),
    ({"stream_type": "video"}, "not a live"),
    ({"live_streams": {"hls": []}}, "no HLS"),
])
def test_refused_sources_are_not_bypassed(patch, reason):
    with pytest.raises(rutube.SourceRefused, match=reason):
        rutube.check_options({**LIVE_OPTS, **patch})


def test_master_playlist_variant_choice():
    master = "\n".join([
        "#EXTM3U",
        '#EXT-X-STREAM-INF:RESOLUTION=640x360,CODECS="avc1.64001f",BANDWIDTH=800000', "360p.m3u8",
        '#EXT-X-STREAM-INF:RESOLUTION=1280x720,CODECS="avc1.64001f",BANDWIDTH=3000000', "https://cdn/720p.m3u8",
        '#EXT-X-STREAM-INF:RESOLUTION=1920x1080,CODECS="avc1.64001f",BANDWIDTH=5500000', "1080p.m3u8",
    ])
    variants = rutube.parse_master(master, "https://cdn.example/a/b/master.m3u8")
    assert [v.height for v in variants] == [360, 720, 1080]
    assert variants[0].url == "https://cdn.example/a/b/360p.m3u8"
    assert rutube.pick_variant(variants, 1080).height == 1080
    assert rutube.pick_variant(variants, 720).height == 720
    assert rutube.pick_variant(variants, 100).height == 360


def test_redact_hides_tokens():
    red = rutube.redact("https://river-1.rutube.ru/stream/TOKEN/123/abc/1080p.m3u8?sig=SECRET")
    assert "TOKEN" not in red and "SECRET" not in red and red.startswith("https://river-1.rutube.ru/")


# ---- FFmpeg commands -----------------------------------------------------------------------
def test_capture_reads_live_at_native_rate_with_timestamps():
    cmd = capture_cmd("https://x/y.m3u8", CaptureConfig(1920, 1080))
    assert "-re" in cmd and "showinfo" in " ".join(cmd) and cmd[-1] == "pipe:1"
    assert cmd[cmd.index("-live_start_index") + 1] == "-1"


def test_hls_output_command(tmp_path):
    cfg = hls.HlsConfig(tmp_path, 1920, 1080, fps=11, segment_s=2, list_size=6)
    for enc in ("h264_nvenc", "libx264"):
        cmd = hls.build_command(cfg, enc)
        s = " ".join(cmd)
        assert "-pix_fmt yuv420p" in s
        assert cmd[cmd.index("-g") + 1] == "22"  # keyframe every segment
        assert cmd[cmd.index("-hls_time") + 1] == "2"
        assert cmd[cmd.index("-hls_list_size") + 1] == "6"
        flags = cmd[cmd.index("-hls_flags") + 1]
        assert "delete_segments" in flags and "temp_file" in flags
        # relative names: the segment pattern has no directory inside the playlist
        assert cmd[cmd.index("-hls_segment_filename") + 1].endswith("segment-%06d.ts")


def test_clean_output_dir_keeps_foreign_files(tmp_path):
    for name in ("index.m3u8", "segment-000001.ts", "preview.jpg", "processed.mp4", "notes.txt"):
        (tmp_path / name).write_text("x")
    hls.clean_output_dir(tmp_path)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["notes.txt", "processed.mp4"]


def test_native_output_reuses_encoder_after_source_reconnect(tmp_path, monkeypatch):
    from unittest.mock import Mock
    import run_native_live as native

    writer = Mock()
    def create(cfg):
        writer.cfg = cfg
        return writer

    monkeypatch.setattr(native, "HlsWriter", create)
    output = native.LiveOutput(tmp_path, 11)
    output.submit(np.zeros((12, 16, 3), dtype=np.uint8))
    output.submit(np.full((6, 8, 3), 255, dtype=np.uint8))
    output.stop()
    writer.start.assert_called_once()
    writer.stop.assert_called_once()
    latest = writer.submit.call_args.args[0]
    assert latest.shape == (12, 16, 3) and np.all(latest == 255)


def test_preview_written_atomically(tmp_path):
    hls.write_jpeg_atomic(tmp_path / "preview.jpg", np.zeros((10, 10, 3), np.uint8))
    assert (tmp_path / "preview.jpg").stat().st_size > 0
    assert not (tmp_path / "preview.tmp.jpg").exists()


# ---- contracts ----------------------------------------------------------------------------
def test_utc_iso_format():
    assert utc_iso(0) == "1970-01-01T00:00:00.000Z"
    assert utc_iso(1.2345) == "1970-01-01T00:00:01.234Z"


def test_worker_payload_valid():
    assert_valid("worker", payloads.worker("live-worker-01", "TensorRT", 9.5))


def test_camera_payload_valid_and_has_no_signed_url():
    cam = payloads.camera(CONFIG, "live-worker-01", 11)
    assert_valid("camera", cam)
    assert cam["source"]["uri"].startswith("https://rutube.ru/play/embed/")


def test_zone_payloads_valid():
    zs = payloads.zones("rutube-live-01", SCENE)
    assert {z["type"] for z in zs} == {"polygon", "line"}
    for z in zs:
        assert_valid("zone", z)


def test_event_payload_valid():
    ev = payloads.line_event(event_id="s-e1", camera_id="rutube-live-01", worker_id="w", session_id="s",
                             zone_id="rutube-live-01-line-sidewalk", epoch_s=1765400000.5, source_time_ms=1234.5,
                             track_id="s-t7", object_class="person", direction="forward", confidence=0.83,
                             visibility_status="healthy")
    assert_valid("event", ev)
    assert ev["data_quality"] == "valid" and ev["timestamp"].endswith("Z")


@pytest.mark.parametrize("count", [3, None])
def test_occupancy_payload_valid(count):
    occ = payloads.occupancy(camera_id="rutube-live-01", worker_id="w", zone_id="z", session_id="s",
                             epoch_s=1765400000.0, source_time_ms=5000, observed_s=5.0, people_count=count,
                             visibility=VIS)
    assert_valid("occupancy", occ)
    if count is None:
        assert occ["data_quality"] == "unavailable"


def test_occupancy_without_signal_has_null_count():
    occ = payloads.occupancy(camera_id="c", worker_id="w", zone_id="z", session_id="s", epoch_s=1765400000.0,
                             source_time_ms=0, observed_s=5.0, people_count=2, visibility=signal_lost())
    assert occ["data_quality"] == "unavailable" and occ["people_count"] is None
    assert_valid("occupancy", occ)


def test_visibility_and_telemetry_payloads_valid():
    assert_valid("visibility", payloads.visibility(camera_id="c", worker_id="w", session_id="s",
                                                   epoch_s=1765400000.0, source_time_ms=1.0, vis=VIS))
    assert_valid("visibility", payloads.visibility(camera_id="c", worker_id="w", session_id="s",
                                                   epoch_s=1765400000.0, source_time_ms=None, vis=signal_lost()))
    tel = payloads.telemetry(camera_id="c", worker_id="w", session_id="s", sequence=3, epoch_s=1765400000.0,
                             source_time_ms=1000.0, source_fps=11.0, inference_fps=9.7, target_fps=11,
                             latency_ms=150.0, dropped=12, processed=300, active_objects={"person": 4, "car": 2},
                             provider="TensorRT", vis=VIS,
                             res={"cpu_percent": 6.1, "ram_bytes": 1_500_000_000, "gpu_percent": 35.0})
    assert_valid("telemetry", tel)
    empty = payloads.telemetry(camera_id="c", worker_id="w", session_id="s", sequence=0, epoch_s=1765400000.0,
                               source_time_ms=None, source_fps=None, inference_fps=None, target_fps=11,
                               latency_ms=None, dropped=0, processed=0, active_objects={}, provider="CPU",
                               vis=signal_lost(), res={})
    assert_valid("telemetry", empty)


def test_no_metric_fields_without_calibration():
    occ = json.dumps(payloads.occupancy(camera_id="c", worker_id="w", zone_id="z", session_id="s", epoch_s=1.0,
                                        source_time_ms=0, observed_s=1, people_count=1, visibility=VIS))
    assert "area" not in occ and "density" not in occ and "speed" not in occ


# ---- visibility ---------------------------------------------------------------------------
def test_frozen_frame_and_dark_sky():
    zones = [np.asarray(z["polygon"]) for z in SCENE["zones"]]
    vis = LiveVisibility(zones)
    rng = np.random.default_rng(0)
    img = rng.integers(60, 200, (360, 640, 3), dtype=np.uint8)
    img[:120] = 5  # dark sky above the street must not degrade the street zones
    first = vis.assess(img, 0.0)
    assert first["status"] == "healthy" and first["coverage"] == 1.0 and first["issues"] == []
    out = None
    for i in range(1, 50):
        out = vis.assess(img, i * 0.1)
    assert "frozen_frame" in out["issues"] and out["status"] == "blind"
