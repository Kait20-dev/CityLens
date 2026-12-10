"""Shared value types. Coordinates are absolute pixels of the processed frame."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

# Class order matches the ObjectClass enum in engine/vision/tracker.hpp
# and the "class" enum in contracts/schemas/tracked_object.schema.json.
CLASS_NAMES: tuple[str, ...] = ("person", "car", "bus", "truck", "bicycle", "motorcycle", "other")
CLASS_ID = {name: i for i, name in enumerate(CLASS_NAMES)}

# COCO-80 index -> CityLens class id. Anything not listed is dropped.
COCO_TO_CITYLENS: dict[int, int] = {
    0: CLASS_ID["person"],
    1: CLASS_ID["bicycle"],
    2: CLASS_ID["car"],
    3: CLASS_ID["motorcycle"],
    5: CLASS_ID["bus"],
    7: CLASS_ID["truck"],
}

VEHICLE_CLASSES = frozenset(CLASS_ID[c] for c in ("car", "bus", "truck", "motorcycle", "bicycle"))


@dataclass
class Detections:
    """Column-oriented detections: boxes (N,4) xyxy float32, scores (N,), classes (N,) int."""

    boxes: np.ndarray
    scores: np.ndarray
    classes: np.ndarray

    @staticmethod
    def empty() -> "Detections":
        return Detections(
            np.zeros((0, 4), np.float32), np.zeros((0,), np.float32), np.zeros((0,), np.int32)
        )

    def __len__(self) -> int:
        return int(self.boxes.shape[0])

    def subset(self, mask_or_idx) -> "Detections":
        return Detections(self.boxes[mask_or_idx], self.scores[mask_or_idx], self.classes[mask_or_idx])

    @staticmethod
    def concat(parts: list["Detections"]) -> "Detections":
        parts = [p for p in parts if len(p)]
        if not parts:
            return Detections.empty()
        return Detections(
            np.concatenate([p.boxes for p in parts]).astype(np.float32),
            np.concatenate([p.scores for p in parts]).astype(np.float32),
            np.concatenate([p.classes for p in parts]).astype(np.int32),
        )
