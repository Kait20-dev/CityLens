"""Cached automatic ground layers and lightweight C++-inspired visibility diagnostics."""

from pathlib import Path
import sys

import cv2 as cv
import numpy as np


def ground_layers(video, crop, model, cache, status):
    """Reuse the project's Segmenter; keep crosswalk evidence separate from sidewalk."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "dataset"))
    from geometry import Segmenter
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "accuracy"))
    from automatic_geometry import stripe_candidates, filtered_components
    cache = Path(cache)
    if cache.exists():
        with np.load(cache) as data:
            return {k: data[k] for k in data.files}
    status["segmentation"] = "Compiling automatic semantic model (CPU, cached)"
    segmenter = Segmenter(model)
    cap = cv.VideoCapture(str(video))
    frames, labels = [], []
    try:
        for t in (32, 36, 40):
            cap.set(cv.CAP_PROP_POS_MSEC, t * 1000)
            ok, frame = cap.read()
            if not ok:
                raise RuntimeError(f"Cannot read segmentation sample at {t}")
            x, y, w, h = crop
            frame = cv.resize(frame[y:y+h, x:x+w], (960, 540), interpolation=cv.INTER_AREA)
            frames.append(frame)
            labels.append(segmenter.detect(frame))
            status["segmentation"] = f"Automatic semantic votes {len(labels)}/3"
    finally:
        cap.release()
    votes = np.stack(labels)
    road = (np.sum(votes == 0, axis=0) >= 2).astype(np.uint8)
    sidewalk, _ = filtered_components(np.sum(votes == 1, axis=0) >= 2)
    obstacles = (np.sum(np.isin(votes, [2,3,4,5,8]), axis=0) >= 2).astype(np.uint8)
    # The original extractor returns only the strongest stripe cluster. Repeat on
    # the remaining measured road to expose multiple crossings, never hand polygons.
    remaining = road.copy()
    crossings = np.zeros_like(road)
    for _ in range(8):
        candidate, count = stripe_candidates(frames, remaining)
        if count < 5 or not candidate.any():
            break
        crossings |= candidate
        remaining[cv.dilate(candidate, np.ones((13,13), np.uint8)) > 0] = 0
    result = {"road": road, "sidewalk": sidewalk, "crosswalk_candidates": crossings,
              "obstacles": obstacles, "pedestrian_candidate": sidewalk | crossings}
    cache.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(cache, **result)
    status["segmentation"] = "Automatic: sidewalk + crosswalk candidates (unverified)"
    return result


class VisibilityDebug:
    """Subset of OpenCvVisibility thresholds, not the compiled production Engine."""
    def __init__(self):
        self.reference = None
        self.scores = np.zeros((8,12), np.float32)
        self.last_t = None

    def assess(self, frame, t):
        gray = cv.cvtColor(cv.resize(frame, (288,192), interpolation=cv.INTER_AREA), cv.COLOR_BGR2GRAY)
        edges = cv.Canny(gray,35,90)
        lap = cv.Laplacian(gray,cv.CV_32F)
        if self.reference is None:
            self.reference = (edges.copy(), lap.copy())
        mask = np.zeros_like(gray)
        reasons = set()
        dt = .2 if self.last_t is None else max(0,min(.5,t-self.last_t))
        self.last_t = t
        for y in range(8):
            for x in range(12):
                sl = np.s_[y*24:(y+1)*24,x*24:(x+1)*24]
                p, e = gray[sl], edges[sl]
                ef = np.mean(e > 0)
                refef = np.mean(self.reference[0][sl] > 0)
                flags = []
                if np.mean(p<25)>.82 and p.std()<14 and ef<.025: flags.append("low light")
                if np.mean(p>245)>.62 and ef<.06: flags.append("glare")
                if refef>.025 and p.std()<8 and ef<min(.018,refef*.3): flags.append("occlusion")
                refvar = self.reference[1][sl].var()
                if refef>.025 and refvar>48 and lap[sl].var()<refvar*.2 and ef<refef*.5: flags.append("blur")
                bad = bool(flags)
                self.scores[y,x] += (bad-self.scores[y,x])*(1-np.exp(-dt/(.33 if bad else .75)))
                if self.scores[y,x] >= .58:
                    mask[sl]=255
                    reasons.update(flags)
        return mask, sorted(reasons)
