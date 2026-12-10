"""Unit tests for the deterministic parts (no model weights needed)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
sys.path.insert(0, str(ROOT))

from citylens_vision.boxes import merge_duplicates, nms, pairwise_iou  # noqa: E402
from citylens_vision.counting import ControlLine, Zone, ZoneCounter  # noqa: E402
from citylens_vision.export import tracked_object  # noqa: E402
from citylens_vision.metrics import match_points  # noqa: E402
from citylens_vision.tiling import Band, TilePlan, grid_windows, run_plan  # noqa: E402
from citylens_vision.tracker import ByteTrackDt, TrackerConfig, TrackOutput  # noqa: E402
from citylens_vision.types import CLASS_ID, Detections  # noqa: E402

P = CLASS_ID["person"]
CAR = CLASS_ID["car"]


def dets(rows):
    a = np.asarray(rows, np.float32).reshape(-1, 6)
    return Detections(a[:, :4], a[:, 4], a[:, 5].astype(np.int32))


# --- tiling -----------------------------------------------------------------

def test_grid_covers_region_and_respects_overlap():
    wins = grid_windows((0, 0, 1920, 1080), 640, 0.25)
    cover = np.zeros((1080, 1920), bool)
    for x0, y0, x1, y1 in wins:
        assert x1 - x0 == 640 and y1 - y0 == 640
        cover[y0:y1, x0:x1] = True
    assert cover.all()
    xs = sorted({w[0] for w in wins})
    assert min(np.diff(xs)) <= 480  # step <= tile*(1-overlap)


def test_plan_bands_and_full_pass():
    plan = TilePlan("tiles", [Band(0, 0.5, 320, 0.25), Band(0.5, 1, 640, 0.25)], full_frame_pass=True)
    wins = plan.windows(1920, 1080, None)
    assert wins[0] == (0, 0, 1920, 1080)
    assert any(w[2] - w[0] == 320 for w in wins) and any(w[2] - w[0] == 640 for w in wins)


class FakeDetector:
    """Returns one fixed person, expressed in each window's local coordinates."""

    def __init__(self, box):
        self.box = np.asarray(box, np.float32)

    def __call__(self, crops, conf):
        out = []
        # windows are reconstructed by the test through the crop's origin attribute
        for c in crops:
            x0, y0 = c.origin
            b = self.box - np.array([x0, y0, x0, y0], np.float32)
            h, w = c.shape[:2]
            if b[2] <= 0 or b[3] <= 0 or b[0] >= w or b[1] >= h:
                out.append(Detections.empty())
                continue
            b = np.clip(b, 0, [w, h, w, h])
            out.append(Detections(b[None], np.array([0.9], np.float32), np.array([P], np.int32)))
        return out


class OriginArray(np.ndarray):
    origin = (0, 0)


def test_tiled_duplicate_is_merged(monkeypatch):
    frame = np.zeros((1080, 1920, 3), np.uint8)
    plan = TilePlan("tiles", [Band(0, 1, 640, 0.3)], full_frame_pass=False)
    wins = plan.windows(1920, 1080, None)
    person = [600, 300, 630, 380]  # straddles several overlapping tiles

    def crops_with_origin(frame, windows):
        res = []
        for x0, y0, x1, y1 in windows:
            c = frame[y0:y1, x0:x1].view(OriginArray)
            c.origin = (x0, y0)
            res.append(c)
        return res

    import citylens_vision.tiling as tiling

    det = FakeDetector(person)
    orig = tiling.run_plan

    def patched(detector, frame, windows, plan, conf, nms_iou):
        class Wrap:
            def __call__(self, crops, conf):
                return detector(crops_with_origin(frame, windows), conf)

        return orig(Wrap(), frame, windows, plan, conf, nms_iou)

    out = patched(det, frame, wins, plan, 0.1, 0.5)
    assert len(out) == 1
    assert pairwise_iou(out.boxes, np.array([person], np.float32))[0, 0] > 0.95


def test_nms_is_class_aware_and_ios():
    d = dets([[0, 0, 10, 20, 0.9, P], [1, 1, 10, 20, 0.8, P], [0, 0, 10, 20, 0.7, CAR], [0, 0, 10, 8, 0.6, P]])
    k = nms(d, 0.5, ios_thr=0.8)
    assert sorted(k.classes.tolist()) == [P, CAR]


def test_merge_keeps_full_extent_over_fragment():
    d = dets([[100, 100, 120, 160, 0.9, P], [100, 100, 120, 130, 0.5, P]])
    m = merge_duplicates(d, 0.55, 0.8)
    assert len(m) == 1 and m.boxes[0, 3] == pytest.approx(160)


# --- tracker ----------------------------------------------------------------

def walk(n, dt, speed_px_s, start=(100.0, 500.0), size=(20.0, 50.0), skip=()):
    """Person walking right at constant speed, sampled every dt seconds."""
    for i in range(n):
        if i in skip:
            continue
        t = i * dt
        x = start[0] + speed_px_s * t
        yield t, dets([[x, start[1], x + size[0], start[1] + size[1], 0.9, P]])


@pytest.mark.parametrize("dt", [1 / 30, 1 / 5, 1 / 2])
def test_single_id_across_frame_rates(dt):
    tr = ByteTrackDt(TrackerConfig())
    ids = set()
    for t, d in walk(int(6 / dt), dt, speed_px_s=80):  # 80 px/s = 1.6 box heights per second
        ids |= {o.tid for o in tr.update(d, t)}
    assert ids == {1}


def test_survives_gap_with_variable_dt():
    tr = ByteTrackDt(TrackerConfig(max_lost_s=1.5))
    ids = set()
    # 5 fps with a 1.0 s hole (detector skipped / occlusion)
    for t, d in walk(40, 0.2, 60, skip=set(range(10, 15))):
        ids |= {o.tid for o in tr.update(d, t)}
    assert ids == {1}


def test_crossing_people_keep_ids():
    tr = ByteTrackDt(TrackerConfig())
    hist = {}
    for i in range(50):
        t = i * 0.2
        a = 100 + 50 * t
        b = 400 - 50 * t
        d = dets([[a, 500, a + 20, 550, 0.9, P], [b, 505, b + 20, 555, 0.85, P]])
        for o in tr.update(d, t):
            side = "L2R" if o.box[0] < 250 and t < 2 or o.box[0] > 250 and t > 4 else None
            hist.setdefault(o.tid, []).append(float(o.box[0]))
    # each id moves monotonically in a single direction
    for xs in hist.values():
        if len(xs) > 5:
            diffs = np.sign(np.diff(xs))
            assert abs(diffs.sum()) >= len(diffs) - 2


def test_person_and_car_never_share_id():
    tr = ByteTrackDt(TrackerConfig())
    tr.update(dets([[100, 100, 140, 200, 0.9, P]]), 0.0)
    tr.update(dets([[100, 100, 140, 200, 0.9, P]]), 0.2)
    out = tr.update(dets([[100, 100, 140, 200, 0.9, CAR]]), 0.4)
    assert all(o.cls == CAR for o in out)
    assert all(o.tid != 1 for o in out)


def test_rejects_time_going_backwards():
    tr = ByteTrackDt()
    tr.update(Detections.empty(), 1.0)
    with pytest.raises(ValueError):
        tr.update(Detections.empty(), 0.5)


# --- counting ---------------------------------------------------------------

def test_line_counts_once_despite_jitter():
    line = ControlLine("gate", (0, 100), (200, 100), hysteresis_px=5)
    ys = [80, 90, 98, 103, 97, 104, 112, 96, 120, 130]  # wobble around the line, then cross for good
    events = [line.update(7, P, (100, y)) for y in ys]
    assert sum(e is not None for e in events) == 1


def test_line_both_directions_and_segment_bounds():
    line = ControlLine("gate", (0, 100), (200, 100), hysteresis_px=5)
    assert line.update(1, P, (50, 80)) is None
    assert line.update(1, P, (50, 120)) is not None
    assert line.update(2, P, (60, 120)) is None
    assert line.update(2, P, (60, 80)) is not None
    # crossing the infinite line far outside the segment does not count
    assert line.update(3, P, (900, 80)) is None
    assert line.update(3, P, (900, 120)) is None
    assert sum(line.counts["forward"].values()) + sum(line.counts["backward"].values()) == 2


def test_zone_counter_requires_presence_and_travel():
    z = ZoneCounter(Zone("z", np.array([[0, 0], [100, 0], [100, 100], [0, 100]], float)), min_obs=3, min_travel_px=10)
    for i in range(5):
        z.update([TrackOutput(1, P, 0.9, np.array([40, 0, 60, 50 + i], np.float32))], i)  # barely moves
        z.update([TrackOutput(2, P, 0.9, np.array([10 + 10 * i, 0, 30 + 10 * i, 50], np.float32))], i)
    assert z.total(P) == 1


# --- metrics / export -------------------------------------------------------

def test_point_matching_one_to_one():
    boxes = np.array([[0, 0, 10, 20], [100, 100, 110, 120], [0, 0, 12, 22]], np.float32)
    pts = np.array([[5, 10], [300, 300]], float)
    m = match_points(boxes, pts, (400, 400), ignore=[])
    assert (m.tp, m.fp, m.fn) == (1, 2, 1)


def test_export_matches_contract_schema():
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads((REPO / "contracts/schemas/tracked_object.schema.json").read_text())
    obj = tracked_object(TrackOutput(12, CAR, 0.87, np.array([-5, 10, 1930, 200], np.float32)), 1920, 1080, "s1a2-")
    jsonschema.validate(obj, schema)
    assert obj["class"] == "car" and obj["track_id"] == "s1a2-12" and obj["speed_mps"] is None


# --- umbrella proxy ---------------------------------------------------------

def test_umbrella_becomes_person_only_when_nobody_is_under_it():
    from citylens_vision.umbrella import UMBRELLA, fuse

    d = dets([
        [100, 100, 140, 115, 0.8, UMBRELLA],   # nobody detected under it -> person
        [300, 100, 340, 115, 0.8, UMBRELLA],   # person already below -> dropped
        [310, 110, 330, 170, 0.9, P],
        [500, 100, 540, 115, 0.1, UMBRELLA],   # too weak -> dropped
    ])
    out = fuse(d)
    assert UMBRELLA not in out.classes
    assert (out.classes == P).sum() == 2
    new = out.boxes[np.argmin(out.scores)]
    assert new[1] == pytest.approx(107.5) and new[3] > 160  # body hangs below the canopy


def test_lost_track_does_not_jump_across_the_frame():
    tr = ByteTrackDt(TrackerConfig(max_lost_s=3.0))
    for i in range(5):
        tr.update(dets([[100 + 4 * i, 500, 120 + 4 * i, 550, 0.9, P]]), i * 0.2)
    # one second of nothing, then a person 12 body heights away
    tr.update(Detections.empty(), 1.4)
    out = tr.update(dets([[700, 500, 720, 550, 0.9, P]]), 1.6)
    assert all(o.tid != 1 for o in out)


def test_reach_cap_limits_long_gap_jumps():
    def run(cap):
        tr = ByteTrackDt(TrackerConfig(max_lost_s=3.0, max_speed_rel=2.0, max_reach_gap_s=cap))
        for i in range(5):
            tr.update(dets([[100, 500, 120, 550, 0.9, P]]), i * 0.2)
        tr.update(Detections.empty(), 2.0)
        # 2.8 s later the nearest person is 4 body heights away: reachable only without the cap
        return {o.tid for o in tr.update(dets([[300, 500, 320, 550, 0.9, P]]), 3.6)}

    assert 1 in run(None)
    assert 1 not in run(1.0)
