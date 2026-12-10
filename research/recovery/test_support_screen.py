from citylens_calib.observations import Box
from refit_window import screen_tracklets


def chain(identity, frames, x):
    return [Box(identity, "person", x, 80, x + 15, 140, 0.9, f) for f in frames]


def test_ambiguous_continuation_does_not_count_twice():
    boxes = chain("first", range(4), 20) + chain("second", range(5, 9), 21)
    kept, rejected = screen_tracklets(boxes, (500, 400))
    assert kept == []
    assert set(rejected) == {"first", "second"}


def test_simultaneous_separate_objects_are_not_merged():
    boxes = chain("first", range(4), 20) + chain("second", range(4), 200)
    kept, rejected = screen_tracklets(boxes, (500, 400))
    assert len(kept) == 8 and rejected == {}


def test_fragment_at_same_frame_boundary_is_not_independent():
    boxes = chain("first", range(4), 20) + chain("second", range(3, 7), 21)
    kept, rejected = screen_tracklets(boxes, (500, 400))
    assert kept == [] and len(rejected) == 2


def test_stationary_car_cannot_supply_heading():
    boxes = [Box("parked", "car", 20, 80, 100, 140, 0.9, f) for f in range(10)]
    kept, rejected = screen_tracklets(boxes, (500, 400))
    assert (
        kept == []
        and rejected["parked"] == "stationary_or_jittering_car_no_independent_heading"
    )
