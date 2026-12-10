import numpy as np
import pytest
from select_region import select_component


def test_component_selection_preserves_holes_and_mode():
    mask = np.zeros((20, 30), np.uint8)
    mask[1:12, 1:12] = 255
    mask[4:6, 4:6] = 0
    mask[1:10, 20:29] = 255
    selected, meta = select_component(mask, (0.1, 0.1))
    assert np.count_nonzero(selected) == 121 - 4
    assert not selected[4, 4] and not selected[3, 23]
    assert meta["mode"] == "semi_automatic_component_selection"


def test_background_click_does_not_invent_region():
    with pytest.raises(ValueError):
        select_component(np.zeros((10, 10), np.uint8), (0.5, 0.5))
