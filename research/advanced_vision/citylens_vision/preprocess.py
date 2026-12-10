"""Classical, non-generative image enhancement for difficult conditions.

Only deterministic contrast/noise operations: nothing here can invent a person or a car.
Every method is off by default and must earn its place in a benchmark
(tools/bench_detect.py --preprocess ...).
"""

from __future__ import annotations

from typing import Callable

import cv2
import numpy as np


def _clahe(img: np.ndarray, clip: float = 2.0, grid: int = 8) -> np.ndarray:
    lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
    l, a, b = cv2.split(lab)
    l = cv2.createCLAHE(clipLimit=clip, tileGridSize=(grid, grid)).apply(l)
    return cv2.cvtColor(cv2.merge((l, a, b)), cv2.COLOR_LAB2BGR)


def _gamma_lut(gamma: float) -> np.ndarray:
    return np.clip(((np.arange(256) / 255.0) ** gamma) * 255.0 + 0.5, 0, 255).astype(np.uint8)


def _auto_gamma(img: np.ndarray, target_mean: float = 0.42) -> np.ndarray:
    """Brightens dark frames only; bright frames pass through unchanged."""
    luma = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    mean = float(luma.mean()) / 255.0
    if mean >= target_mean or mean <= 0.01:
        return img
    gamma = float(np.clip(np.log(target_mean) / np.log(mean), 0.4, 1.0))
    return cv2.LUT(img, _gamma_lut(gamma))


def _local_contrast(img: np.ndarray, amount: float = 0.6, sigma: float = 3.0) -> np.ndarray:
    blur = cv2.GaussianBlur(img, (0, 0), sigma)
    return cv2.addWeighted(img, 1 + amount, blur, -amount, 0)


def _denoise(img: np.ndarray) -> np.ndarray:
    # Bilateral is ~20x cheaper than NL-means at 1080p and keeps edges of small figures.
    return cv2.bilateralFilter(img, d=5, sigmaColor=25, sigmaSpace=5)


def _lowlight(img: np.ndarray) -> np.ndarray:
    return _clahe(_auto_gamma(img), clip=2.0)


METHODS: dict[str, Callable[[np.ndarray], np.ndarray]] = {
    "none": lambda x: x,
    "clahe": _clahe,
    "gamma": _auto_gamma,
    "local_contrast": _local_contrast,
    "denoise": _denoise,
    "lowlight": _lowlight,
}


def get(name: str) -> Callable[[np.ndarray], np.ndarray]:
    try:
        return METHODS[name]
    except KeyError:
        raise ValueError(f"unknown preprocess {name!r}; choose from {sorted(METHODS)}") from None
