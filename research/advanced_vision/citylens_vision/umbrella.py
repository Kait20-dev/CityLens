"""Umbrella proxy for pedestrians in rain (optional, off by default).

Seen from a raised camera, a person under an open umbrella is often reduced to the
umbrella itself; COCO detectors then report `umbrella` (COCO 25) but no `person`.
An umbrella in a pedestrian scene is carried by somebody, so an umbrella with no
person box under it becomes one person detection. This is evidence-based (the model
did detect the object), but it is still an inference about an unseen body, so:
  * it is reported with its own lower score (umbrella score x `score_factor`),
  * it is never applied to umbrellas that already have a person under them,
  * whether it is enabled is decided by the tune split, and its effect is reported
    separately in the benchmark.
"""

from __future__ import annotations

import numpy as np

from .boxes import pairwise_inter, area
from .types import CLASS_ID, Detections

UMBRELLA = 1000  # internal class id; never leaves this module
PERSON = CLASS_ID["person"]


def fuse(d: Detections, score_factor: float = 0.8, body_aspect: float = 1.6, min_score: float = 0.25) -> Detections:
    um = d.classes == UMBRELLA
    if not um.any():
        return d
    rest = d.subset(~um)
    u = d.subset(um & (d.scores >= min_score))
    persons = rest.boxes[rest.classes == PERSON]
    new_b, new_s = [], []
    for b, s in zip(u.boxes, u.scores):
        uw = b[2] - b[0]
        cx = (b[0] + b[2]) / 2
        # body hangs below the umbrella centre; width ~ 0.6 of the canopy
        body = np.array([cx - 0.3 * uw, (b[1] + b[3]) / 2, cx + 0.3 * uw, (b[1] + b[3]) / 2 + body_aspect * uw], np.float32)
        if len(persons):
            inter = pairwise_inter(body[None], persons)[0]
            # someone already detected under this umbrella
            if (inter / np.maximum(np.minimum(area(body[None])[0], area(persons)), 1e-9) > 0.3).any():
                continue
        new_b.append(body)
        new_s.append(s * score_factor)
    if not new_b:
        return rest
    return Detections.concat(
        [rest, Detections(np.asarray(new_b, np.float32), np.asarray(new_s, np.float32), np.full(len(new_b), PERSON, np.int32))]
    )
