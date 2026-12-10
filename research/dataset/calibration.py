"""Provisional ground-plane calibration from line convergence and independent size priors."""

from itertools import combinations
import math

import cv2 as cv
import numpy as np
import onnxruntime as ort

from geometry import cross, intersection, unit


def vanishing_point(lines, direction, center, span):
    selected = []
    for a, b in lines:
        delta = b - a
        if np.linalg.norm(delta) < 24 or abs(cross(unit(delta), direction)) > 0.33:
            continue
        if np.linalg.norm((a + b) / 2 - center) > span:
            continue
        selected.append((a, b, unit(delta)))
    if len(selected) < 4:
        return None
    selected.sort(key=lambda line: np.linalg.norm(line[1] - line[0]), reverse=True)
    selected = selected[:30]
    best = None
    for (a, b, d1), (c, d, d2) in combinations(selected, 2):
        if abs(cross(d1, d2)) < 0.028:
            continue
        point = intersection(a, b, c, d)
        if np.linalg.norm(point - center) > span * 14 or np.linalg.norm(point - center) < 30:
            continue
        agree = [(e, f, u) for e, f, u in selected
                 if abs(cross(u, point - e)) <= max(3.0, np.linalg.norm(point - e) * .014)]
        if len(agree) < 4 or len(agree) < 0.40 * len(selected):
            continue
        offsets = [cross(direction, (e+f)/2-center) for e,f,_ in agree]
        if max(offsets) - min(offsets) < 24:
            continue
        score = sum(np.linalg.norm(e - f) for e, f, _ in agree)
        if best is None or score > best[0]:
            best = (score, agree)
    if best is None:
        return None
    normals = np.array([[-u[1], u[0]] for _, _, u in best[1]])
    rhs = [np.dot(normal, item[0]) for normal, item in zip(normals, best[1])]
    result, _, rank, _ = np.linalg.lstsq(normals, rhs, rcond=None)
    return (result, len(best[1])) if rank == 2 else None


class Anchors:
    """Sparse YOLOX checks used for scale candidates and small-object diagnostics."""

    def __init__(self, path):
        settings = ort.SessionOptions()
        settings.intra_op_num_threads = 2
        self.session = ort.InferenceSession(str(path), sess_options=settings, providers=["CPUExecutionProvider"])
        shape = self.session.get_inputs()[0].shape
        if shape != [1, 3, 416, 416]:
            raise ValueError(f"Expected raw YOLOX-Tiny input [1,3,416,416], got {shape}")
        cells = [(x, y, stride) for stride in (8, 16, 32)
                 for y in range(416 // stride) for x in range(416 // stride)]
        self.grid = np.array(cells, np.float32)

    def detect(self, frame):
        h, w = frame.shape[:2]
        ratio = min(416 / w, 416 / h)
        resized = cv.resize(frame, (int(w * ratio), int(h * ratio)))
        padded = np.full((416, 416, 3), 114, np.float32)
        padded[:resized.shape[0], :resized.shape[1]] = resized
        raw = self.session.run(None, {self.session.get_inputs()[0].name:
            np.ascontiguousarray(padded.transpose(2, 0, 1)[None])})[0][0]
        if raw.shape != (3549, 85):
            raise ValueError(f"Unexpected YOLOX output {raw.shape}")
        classes = np.argmax(raw[:, 5:], axis=1)
        scores = raw[:, 4] * raw[np.arange(len(raw)), classes + 5]
        results = []
        for cls in (0, 2):
            indices = np.flatnonzero((classes == cls) & (scores >= .25))
            cells, proposals = self.grid[indices], raw[indices]
            centers = (proposals[:, :2] + cells[:, :2]) * cells[:, 2:] / ratio
            dims = np.exp(np.clip(proposals[:, 2:4], -12, 12)) * cells[:, 2:] / ratio
            boxes = np.concatenate([centers - dims/2, dims], axis=1)
            keep = cv.dnn.NMSBoxes(boxes.tolist(), scores[indices].tolist(), .25, .45)
            for i in np.asarray(keep).reshape(-1).astype(int):
                x, y, bw, bh = boxes[i]
                if x < 1 or y < 1 or x+bw >= w-1 or y+bh >= h-1:
                    continue
                results.append((int(cls), float(scores[indices[i]]), float(x+bw/2), float(y), float(y+bh)))
        return results


def camera_height(boxes, center, focal, normal):
    estimates = []
    vehicles = []
    for cls, score, x, top, bottom in boxes:
        if score < .5 or bottom - top < 22:
            continue
        foot = np.r_[((x, bottom) - center) / focal, 1.]
        head = np.r_[((x, top) - center) / focal, 1.]
        denominator = normal @ foot
        if denominator < .035:
            continue
        left = np.cross(head, foot / denominator)
        right = np.cross(head, normal)
        height = (1.70 if cls == 0 else 1.55) * (left @ right) / max(left @ left, 1e-12)
        residual = np.linalg.norm(left * height - (1.70 if cls == 0 else 1.55) * right)
        if 2 <= height <= 40 and residual <= .15:
            (estimates if cls == 0 else vehicles).append(float(height))
    return estimates, vehicles


def calibrate(frame, axis, transverse, boxes):
    h, w = frame.shape[:2]
    center = np.array([w / 2, h / 2])
    location = axis.mean(axis=0)
    span = 0.55 * math.hypot(w, h)
    edges = cv.Canny(cv.cvtColor(frame, cv.COLOR_BGR2GRAY), 55, 150)
    raw = cv.HoughLinesP(edges, 1, np.pi / 360, 28, minLineLength=30, maxLineGap=12)
    if raw is None:
        return {"quality": "unavailable", "reason": "no_structural_edges"}, None
    lines = raw.reshape(-1, 2, 2).astype(float)
    long_vp = vanishing_point(lines, unit(axis[1] - axis[0]), location, span)
    cross_vp = vanishing_point(lines, unit(transverse[1] - transverse[0]), location, span)
    if long_vp is None or cross_vp is None:
        return {"quality": "unavailable", "reason": "insufficient_independent_vanishing_points"}, None
    v1, n1 = long_vp
    v2, n2 = cross_vp
    f2 = -float((v1 - center) @ (v2 - center))
    details = {"vanishing_points_px": [v1.tolist(), v2.tolist()], "structural_line_support": [n1, n2]}
    if not (.40 * w)**2 <= f2 <= (4 * w)**2:
        return {**details, "quality": "unavailable", "reason": "inconsistent_camera_intrinsics"}, None
    focal = math.sqrt(f2)
    normal = np.cross(np.r_[(v1 - center) / focal, 1.], np.r_[(v2 - center) / focal, 1.])
    normal /= np.linalg.norm(normal)
    if normal @ np.r_[(location - center) / focal, 1.] < 0:
        normal *= -1
    people, cars = camera_height(boxes, center, focal, normal)
    details.update(person_scale_candidates=len(people), vehicle_scale_candidates=len(cars))
    if len(people) < 5:
        return {**details, "quality": "unavailable", "reason": "insufficient_person_scale_anchors"}, None
    height = float(np.median(people))
    relative_mad = float(np.median(np.abs(np.array(people) - height)) / height)
    car_height = float(np.median(cars)) if cars else None
    details.update(camera_height_m=height, relative_mad=relative_mad, vehicle_height_check_m=car_height)
    if relative_mad > .23 or (len(cars) >= 3 and abs(car_height-height) / height > .45):
        return {**details, "quality": "unavailable", "reason": "unstable_size_anchors"}, None

    def project(pixels):
        rays = np.column_stack([(pixels-center)/focal, np.ones(len(pixels))])
        scale = rays @ normal
        if np.any(scale < .035):
            raise ValueError("Ground region too close to the estimated horizon")
        return height * rays / scale[:, None]

    return {**details, "quality": "provisional", "method": "two_ground_vps_person_height_prior"}, project


def dimensions(project, axis, mask, *, full_area=False):
    longitudinal = project(axis)
    along = longitudinal[1] - longitudinal[0]
    along /= np.linalg.norm(along)
    y, x = np.where(mask)
    pixels = np.column_stack((x, y))
    points = project(pixels)
    extent = (points - longitudinal[0]) @ along
    lower, upper = np.quantile(extent, [.01, .99])
    length = float(upper - lower)
    grid = pixels if full_area else pixels[(extent >= lower) & (extent <= upper)]
    corners = [project(grid + offset) for offset in [[-.5,-.5], [.5,-.5], [.5,.5], [-.5,.5]]]
    area = float((np.linalg.norm(np.cross(corners[1]-corners[0], corners[2]-corners[0]), axis=1)
                  + np.linalg.norm(np.cross(corners[2]-corners[0], corners[3]-corners[0]), axis=1)).sum() / 2)
    if not (0 < length < 200 and 0 < area < 15000):
        raise ValueError("Unstable ground-plane dimensions")
    return {"length_m": length, "width_m": area / length, "area_m2": area}
