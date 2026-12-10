"""Paired YOLOX evaluation on local reviewed frames, with full/crop/tiled inference."""

import argparse
from collections import Counter
from dataclasses import dataclass
import json
from pathlib import Path
from statistics import median
import time

import cv2 as cv
import numpy as np
import onnxruntime as ort


@dataclass
class Detection:
    box: tuple[float, float, float, float]
    score: float


def iou(a, b):
    x = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    y = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    area = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - x * y
    return x * y / area if area else 0


def suppress(detections, threshold=0.45):
    kept = []
    for detection in sorted(detections, key=lambda x: -x.score):
        if not any(iou(detection.box, previous.box) > threshold for previous in kept):
            kept.append(detection)
    return kept


class Yolo:
    def __init__(self, path, provider, profile=None):
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2
        if profile is not None:
            opts.enable_profiling = True
            opts.profile_file_prefix = str(profile)
        if provider not in ort.get_available_providers():
            raise RuntimeError(f"Execution provider unavailable: {provider}")
        self.session = ort.InferenceSession(
            str(path), sess_options=opts, providers=[provider]
        )
        self.session.disable_fallback()
        if self.session.get_providers()[0] != provider:
            raise RuntimeError(
                f"Unexpected execution provider: {self.session.get_providers()}"
            )
        inp = self.session.get_inputs()[0]
        self.name = inp.name
        batch, channels, height, width = inp.shape
        if (
            batch != 1
            or channels != 3
            or not all(isinstance(d, int) and d % 32 == 0 for d in (height, width))
        ):
            raise ValueError(f"Expected static YOLOX input [1,3,H,W], got {inp.shape}")
        self.size = width, height
        self.grid = np.array(
            [
                (x, y, stride)
                for stride in (8, 16, 32)
                for y in range(height // stride)
                for x in range(width // stride)
            ]
        )
        self.predict(np.zeros((480, 640, 3), np.uint8))

    def predict(self, frame):
        h, w = frame.shape[:2]
        iw, ih = self.size
        scale = min(iw / w, ih / h)
        canvas = np.full((ih, iw, 3), 114, np.float32)
        small = cv.resize(frame, (max(1, int(w * scale)), max(1, int(h * scale))))
        canvas[: small.shape[0], : small.shape[1]] = small
        tensor = np.ascontiguousarray(canvas.transpose(2, 0, 1)[None])
        values = self.session.run(None, {self.name: tensor})[0]
        if values.shape != (1, len(self.grid), 85):
            raise ValueError(f"Expected raw COCO YOLOX output, got {values.shape}")
        raw = values[0]
        scores = raw[:, 4] * raw[:, 5]
        indices = np.flatnonzero(
            (scores >= 0.25) & (np.argmax(raw[:, 5:], axis=1) == 0)
        )
        boxes, grid = raw[indices], self.grid[indices]
        center = (boxes[:, :2] + grid[:, :2]) * grid[:, 2:] / scale
        half = np.exp(np.clip(boxes[:, 2:4], -12, 12)) * grid[:, 2:] / (2 * scale)
        corners = np.column_stack((center - half, center + half))
        corners = np.clip(corners, 0, [w, h, w, h])
        return [
            Detection(tuple(row.tolist()), float(scores[i]))
            for row, i in zip(corners, indices)
            if row[2] > row[0] and row[3] > row[1]
        ]


def views(frame, polygon, mode):
    h, w = frame.shape[:2]
    if mode == "full":
        return [(0, 0, w, h)]
    if mode == "roi":
        x, y, width, height = cv.boundingRect(polygon)
        pad = max(30, round(0.18 * max(width, height)))
        return [
            (
                max(0, x - pad),
                max(0, y - pad),
                min(w, x + width + pad),
                min(h, y + height + pad),
            )
        ]
    if mode == "tile":
        tw, th = round(w * 0.62), round(h * 0.62)
        return [(x, y, x + tw, y + th) for x in (0, w - tw) for y in (0, h - th)]
    raise ValueError(f"Unknown inference mode: {mode}")


def predict_frame(model, frame, polygon, mode):
    translated = []
    for x0, y0, x1, y1 in views(frame, polygon, mode):
        for d in model.predict(frame[y0:y1, x0:x1]):
            x, y, r, b = d.box
            translated.append(Detection((x + x0, y + y0, r + x0, b + y0), d.score))
    return [
        d
        for d in suppress(translated)
        if cv.pointPolygonTest(polygon, ((d.box[0] + d.box[2]) / 2, d.box[3]), False)
        >= 0
    ]


def score(detections, labels, threshold, ignore=()):
    """Match one truth box per detection in confidence order, with duplicate predictions as FP."""
    remaining = set(range(len(labels)))
    matched = false_positives = 0
    for detection in sorted(detections, key=lambda x: -x.score):
        best = max(
            remaining, key=lambda i: (iou(detection.box, labels[i]), -i), default=None
        )
        if best is not None and iou(detection.box, labels[best]) >= threshold:
            remaining.remove(best)
            matched += 1
        elif not any(iou(detection.box, box) >= 0.3 for box in ignore):
            false_positives += 1
    return matched, false_positives, len(remaining)


def summary(rows, iou_limit):
    reviewed = [r for r in rows if r["reviewed"]]
    tp, fp, fn = (
        map(sum, zip(*(r[f"iou_{iou_limit}"] for r in reviewed)))
        if reviewed
        else (0, 0, 0)
    )
    return {
        "reviewed_frames": len(reviewed),
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall": tp / (tp + fn) if tp + fn else None,
        "f1": 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None,
        "median_frame_ms": median(r["frame_ms"] for r in rows),
    }


def run_evaluation(frame_index, output, variants, provider, profile=False):
    entries = json.loads(frame_index.read_text())
    output.mkdir(parents=True, exist_ok=True)
    results = {}
    models = {}
    for name, mode, path in variants:
        if path not in models:
            models[path] = Yolo(
                path, provider, output / f"ort-{name}" if profile else None
            )
        model = models[path]
        group = []
        overlays = output / name
        overlays.mkdir(exist_ok=True)
        for record in entries:
            frame = cv.imread(str(frame_index.parent / record["file"]))
            if frame is None:
                raise ValueError(f"Cannot read frame {record['id']}")
            h, w = frame.shape[:2]
            polygon = np.array(
                [(p["x"] * (w - 1), p["y"] * (h - 1)) for p in record["roi"]],
                np.float32,
            )
            before = time.perf_counter()
            detections = predict_frame(model, frame, polygon, mode)
            elapsed = (time.perf_counter() - before) * 1000
            labels = record.get("boxes_xyxy", [])
            status = record["label_status"] == "reviewed"
            group.append(
                {
                    "id": record["id"],
                    "scene": record["scene"],
                    "split": record["split"],
                    "reviewed": status,
                    "frame_ms": elapsed,
                    "detections": [
                        {"box": d.box, "score": d.score} for d in detections
                    ],
                    **(
                        {
                            f"iou_{t}": score(
                                detections, labels, t, record.get("ignore_xyxy", [])
                            )
                            for t in (0.3, 0.5)
                        }
                        if status
                        else {}
                    ),
                }
            )
            cv.polylines(
                frame, [np.rint(polygon).astype(np.int32)], True, (255, 210, 0), 2
            )
            for x1, y1, x2, y2 in labels:
                cv.rectangle(
                    frame,
                    (round(x1), round(y1)),
                    (round(x2), round(y2)),
                    (60, 210, 60),
                    2,
                )
            for d in detections:
                x1, y1, x2, y2 = map(round, d.box)
                cv.rectangle(frame, (x1, y1), (x2, y2), (0, 90, 255), 2)
            cv.imwrite(str(overlays / f"{record['id']}.jpg"), frame)
        basis = {"all": group}
        for split in ("development", "validation"):
            rows = [r for r in group if r["split"] == split]
            if rows:
                basis[split] = rows
        results[name] = {
            "mode": mode,
            "input_size": model.size,
            "provider": provider,
            "scores": {
                name: {str(t): summary(rows, t) for t in (0.3, 0.5)}
                for name, rows in basis.items()
            },
            "frames": group,
        }
        (output / "detections.json").write_text(
            json.dumps(results, indent=2, allow_nan=False) + "\n"
        )
        print(name, results[name]["scores"]["all"]["0.5"], flush=True)
    if profile:
        proof = {}
        for path, model in models.items():
            file = Path(model.session.end_profiling())
            runs = json.loads(file.read_text())
            provider_counts = Counter(
                item["args"]["provider"]
                for item in runs
                if item.get("cat") == "Node" and item.get("args", {}).get("provider")
            )
            proof[Path(path).name] = {
                "requested_provider": provider,
                "executed_node_intervals": dict(provider_counts),
            }
        (output / "provider-proof.json").write_text(json.dumps(proof, indent=2) + "\n")
        if any(
            not entry["executed_node_intervals"].get(provider)
            for entry in proof.values()
        ):
            raise RuntimeError(f"No measured graph nodes executed on {provider}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("frames", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--variant",
        nargs=3,
        action="append",
        required=True,
        metavar=("NAME", "MODE", "MODEL"),
    )
    parser.add_argument(
        "--provider",
        choices=["CPUExecutionProvider", "CUDAExecutionProvider"],
        default="CPUExecutionProvider",
    )
    parser.add_argument(
        "--profile",
        action="store_true",
        help="Verify observed operator placement in ORT profile",
    )
    args = parser.parse_args()
    run_evaluation(
        args.frames,
        args.output,
        args.variant,
        args.provider,
        args.profile or args.provider == "CUDAExecutionProvider",
    )


if __name__ == "__main__":
    main()
