"""Extract a control section and segment usable pedestrian ground from local frames."""

from pathlib import Path
import math

import cv2 as cv
import numpy as np


def read_image(path):
    frame = cv.imread(str(path))
    if frame is None:
        raise ValueError(f"Cannot read image: {Path(path).name}")
    return frame


def reduce(image, width=960):
    return cv.resize(image, (width, round(image.shape[0] * width / image.shape[1])), interpolation=cv.INTER_AREA)


def register(screenshot, frame):
    sift = cv.SIFT_create(nfeatures=3500)
    key1, desc1 = sift.detectAndCompute(cv.cvtColor(screenshot, cv.COLOR_BGR2GRAY), None)
    key2, desc2 = sift.detectAndCompute(cv.cvtColor(frame, cv.COLOR_BGR2GRAY), None)
    if desc1 is None or desc2 is None:
        raise ValueError("Insufficient image features")
    pairs = cv.BFMatcher().knnMatch(desc1, desc2, k=2)
    good = [pair[0] for pair in pairs if len(pair) == 2 and pair[0].distance < 0.73 * pair[1].distance]
    if len(good) < 12:
        raise ValueError("Insufficient reference/frame matches")
    source = np.float32([key1[m.queryIdx].pt for m in good])
    target = np.float32([key2[m.trainIdx].pt for m in good])
    matrix, flags = cv.estimateAffine2D(source, target, method=cv.RANSAC, ransacReprojThreshold=3)
    if matrix is None or int(flags.sum()) < 12:
        raise ValueError("Unreliable reference/frame alignment")
    inliers = flags.ravel().astype(bool)
    residual = np.linalg.norm(cv.transform(source[None, inliers], matrix)[0] - target[inliers], axis=1)
    if np.linalg.det(matrix[:, :2]) <= 0 or np.median(residual) > 2:
        raise ValueError("Invalid reference/frame alignment")
    return matrix, int(inliers.sum()), float(np.median(residual))


def unit(vector):
    length = np.linalg.norm(vector)
    if length <= 1e-8:
        raise ValueError("Degenerate direction")
    return vector / length


def cross(a, b):
    return float(a[0] * b[1] - a[1] * b[0])


def intersection(a, b, c, d):
    denominator = cross(b - a, d - c)
    if abs(denominator) < 1e-8:
        return None
    return a + (b - a) * (cross(c - a, d - c) / denominator)


def red_axes(image):
    hue, saturation, value = cv.split(cv.cvtColor(image, cv.COLOR_BGR2HSV))
    red = (((hue <= 12) | (hue >= 174)) & (saturation >= 105) & (value >= 115)).astype(np.uint8)
    raw = cv.HoughLinesP(red * 255, 1, np.pi / 360, 24, minLineLength=34, maxLineGap=12)
    if raw is None:
        raise ValueError("No reference strokes detected")
    lines = sorted(raw.reshape(-1, 2, 2).astype(float),
                   key=lambda line: np.linalg.norm(line[1] - line[0]), reverse=True)
    axis = lines[0]
    axis_direction = unit(axis[1] - axis[0])
    for candidate in lines[1:]:
        direction = unit(candidate[1] - candidate[0])
        if abs(cross(axis_direction, direction)) < 0.40:
            continue
        joint = intersection(*axis, *candidate)
        if joint is None:
            continue
        near_axis = np.dot(joint - axis[0], axis_direction)
        near_candidate = np.dot(joint - candidate[0], direction)
        if (-18 <= near_axis <= np.linalg.norm(axis[1] - axis[0]) + 18 and
                -18 <= near_candidate <= np.linalg.norm(candidate[1] - candidate[0]) + 18):
            return axis, candidate
    raise ValueError("No transverse reference stroke detected")


def guide_for(screenshot, frame, axes=None):
    if axes:
        axis, width = (np.array(line, dtype=float) * (np.array(frame.shape[:2][::-1]) - 1) for line in axes)
        alignment = {"method": "reviewed_frame_axes"}
    else:
        matrix, matches, error = register(screenshot, frame)
        axis, width = cv.transform(np.array(red_axes(screenshot)), matrix)
        alignment = {"method": "sift_affine_red_strokes", "inliers": matches, "median_error_px": error}
    # The original cross-section may start at one side of the displayed center stroke.
    # Preserve its location when translating it to both ends of the control section.
    joint = intersection(*axis, *width)
    if joint is None:
        raise ValueError("Degenerate control section")
    guide = np.array([axis[0] + width[0] - joint, axis[1] + width[0] - joint,
                      axis[1] + width[1] - joint, axis[0] + width[1] - joint])
    # Small image misalignments at the edge should not project outside the frame.
    limits = np.array(frame.shape[:2][::-1]) - 1
    guide = np.clip(guide, 0, limits)
    if abs(cv.contourArea(guide.astype(np.float32))) < 100:
        raise ValueError("Control section occupies too few pixels")
    return axis, width, guide, alignment


def normalized(points, shape):
    limits = np.array(shape[:2][::-1]) - 1
    return [{"x": float(x), "y": float(y)} for x, y in np.clip(np.asarray(points) / limits, 0, 1)]


def polygon_mask(shape, polygon):
    mask = np.zeros(shape[:2], np.uint8)
    cv.fillPoly(mask, [np.rint(polygon).astype(np.int32)], 1)
    return mask


def export_overlay(frame, path, axis, width, guide, usable=None, counting=None):
    output = frame.copy()
    if usable is not None:
        foreground = usable > 0
        output[foreground] = (0.50 * output[foreground] + [10, 95, 10]).astype(np.uint8)
    cv.polylines(output, [np.rint(guide).astype(np.int32)], True, (255, 210, 0), 2)
    for line, color in [(axis, (255, 100, 0)), (width, (0, 220, 255)), (counting, (255, 0, 255))]:
        if line is not None:
            a, b = np.rint(line).astype(int)
            cv.line(output, a, b, color, 3, cv.LINE_AA)
    cv.imwrite(str(path), output)


class Segmenter:
    def __init__(self, path):
        import openvino as ov

        core = ov.Core()
        model = core.read_model(str(path))
        self.model = core.compile_model(model, "CPU", {"INFERENCE_NUM_THREADS": 3})
        self.shape = list(self.model.input(0).shape)
        if self.shape != [1, 3, 1024, 2048]:
            raise ValueError(f"Unexpected semantic-segmentation-adas-0001 input {self.shape}")

    def detect(self, frame):
        _, _, height, width = self.shape
        data = cv.resize(frame, (width, height)).transpose(2, 0, 1)
        result = self.model([np.ascontiguousarray(data[None], dtype=np.float32)])[0]
        if result.shape != (1, 1, height, width):
            raise ValueError(f"Unexpected segmentation output {result.shape}")
        return cv.resize(result[0, 0].astype(np.uint8),
                         frame.shape[:2][::-1], interpolation=cv.INTER_NEAREST)


def crossing_stripes(frame, corridor, transverse):
    gray = cv.cvtColor(frame, cv.COLOR_BGR2GRAY)
    white = cv.morphologyEx(gray, cv.MORPH_TOPHAT, cv.getStructuringElement(cv.MORPH_RECT, (13, 13)))
    candidates = ((white >= 19) & (gray >= 135) & (corridor > 0)).astype(np.uint8)
    candidates = cv.morphologyEx(candidates, cv.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    groups, _ = cv.findContours(candidates, cv.RETR_EXTERNAL, cv.CHAIN_APPROX_SIMPLE)
    direction = unit(transverse[1] - transverse[0])
    stripes = []
    for group in groups:
        if cv.contourArea(group) < 14:
            continue
        box = cv.boxPoints(cv.minAreaRect(group))
        sides = np.roll(box, -1, axis=0) - box
        lengths = np.linalg.norm(sides, axis=1)
        major = sides[int(np.argmax(lengths))]
        if min(lengths) >= 1.0 and max(lengths) >= 2.2*min(lengths) and abs(unit(major) @ direction) > .67:
            stripes.append(group)
    if len(stripes) < 3:
        return None, len(stripes)
    hull = cv.convexHull(np.concatenate(stripes, axis=0))
    return polygon_mask(frame.shape, hull[:, 0]), len(stripes)


def usable_space(frames, labels, guide, transverse, kind):
    corridor = polygon_mask(frames[0].shape, guide)
    votes = np.stack(labels)
    majority = len(labels)//2 + 1
    # Walls, fencing, poles, vegetation and terrain should not be filled as pavement.
    permanent = np.sum(np.isin(votes, [2, 3, 4, 5, 6, 7, 8, 9]), axis=0) >= majority
    pavement = np.sum(votes == 1, axis=0) >= majority
    stripe_count = 0
    if kind == "crosswalk":
        results = [crossing_stripes(frame, corridor, transverse) for frame in frames]
        stripe_count = max(count for _, count in results)
        masks = [mask for mask, _ in results if mask is not None]
        if not masks:
            return np.zeros_like(corridor), stripe_count
        stripe_support = np.sum(masks, axis=0) >= len(masks)//2 + 1
        pavement = stripe_support & (np.sum(np.isin(votes, [0, 1]), axis=0) >= majority)
    mask = (pavement & (corridor > 0) & ~permanent).astype(np.uint8)
    components, labels, stats, _ = cv.connectedComponentsWithStats(mask)
    for index in range(1, components):
        if stats[index, cv.CC_STAT_AREA] < max(12, int(corridor.sum() * .004)):
            mask[labels == index] = 0
    return mask, stripe_count


def surface_profile(mask, axis, transverse):
    a, b = axis
    t = unit(transverse[1] - transverse[0])
    y, x = np.where(mask)
    if len(x) < 20:
        return [], None, None
    points = np.column_stack((x, y))
    coordinates = np.linalg.solve(np.column_stack((b-a, t)), (points-a).T).T
    centerline, widths, sections = [], [], []
    for position in np.linspace(.07, .93, 17):
        stripe = coordinates[(np.abs(coordinates[:, 0]-position) < .035), 1]
        if len(stripe) < 12:
            continue
        near, far = np.quantile(stripe, [.05, .95])
        origin = a + (b-a)*position
        centerline.append((origin + (near+far)/2*t).tolist())
        widths.append(float(far-near))
        sections.append((abs(position-.5), [origin+near*t, origin+far*t]))
    counting = min(sections, key=lambda section: section[0])[1] if sections else None
    return centerline, float(np.median(widths)) if widths else None, counting
