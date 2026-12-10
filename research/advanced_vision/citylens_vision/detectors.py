"""ONNX Runtime detector adapters.

Each adapter takes BGR uint8 images (any size) and returns Detections in the
coordinates of that image, already mapped to CityLens classes. Pre/post-processing
is deliberately explicit so it can be reproduced in the C++ engine.
"""

from __future__ import annotations

import os
import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
import onnxruntime as ort

from .types import COCO_TO_CITYLENS, Detections
from .umbrella import UMBRELLA

_COCO_KEEP = np.array(sorted(COCO_TO_CITYLENS), dtype=np.int64)
_COCO_UMBRELLA = 25
_COCO_KEEP_U = np.array(sorted(list(COCO_TO_CITYLENS) + [_COCO_UMBRELLA]), dtype=np.int64)
_COCO_LUT = np.full(91, -1, np.int32)
for _coco, _cl in COCO_TO_CITYLENS.items():
    _COCO_LUT[_coco] = _cl
_COCO_LUT[_COCO_UMBRELLA] = UMBRELLA  # only emitted when umbrella_proxy=True
_DLL_HANDLES = []


def preload_cuda():
    if os.name == "nt" and not _DLL_HANDLES:
        import nvidia.cudnn
        bins = list(Path(next(iter(nvidia.cudnn.__path__))).resolve().parent.glob("*/bin"))
        for folder in bins:
            _DLL_HANDLES.append(os.add_dll_directory(str(folder)))
        os.environ["PATH"] = os.pathsep.join(map(str, bins)) + os.pathsep + os.environ["PATH"]
    ort.preload_dlls(directory="")


def verify_cuda_execution(session):
    if not getattr(session, "_needs_cuda_proof", False):
        return
    file = Path(session.end_profiling())
    counts = Counter(e["args"]["provider"] for e in json.loads(file.read_text())
                     if e.get("cat") == "Node" and e.get("args", {}).get("provider"))
    events=json.loads(file.read_text())
    shape_mode=getattr(session,'_allow_cpu_shapes',False)
    cpu=[e['args'] for e in events if e.get('cat')=='Node' and e.get('args',{}).get('provider')=='CPUExecutionProvider']
    metadata_ops={'Shape','Gather','Unsqueeze','Squeeze','Concat','Reshape','Cast','Slice','Add','Mul','Sub','Div','ConstantOfShape','Equal','Where','Expand','Range','Size'}
    safe_metadata=shape_mode and all(e.get('op_name') in metadata_ops and int(e.get('output_size',1000000))<=4096 for e in cpu)
    if not counts.get("CUDAExecutionProvider") or (set(counts) != {"CUDAExecutionProvider"} and not safe_metadata):
        raise RuntimeError(f"CUDA-only execution proof failed: {counts}")
    session._needs_cuda_proof = False
    session.cuda_proof = dict(counts)
    print(f"CUDA operator proof: {dict(counts)}", flush=True)


def make_session(model_path: str | Path, threads: int | None = None, device: str = "cpu") -> ort.InferenceSession:
    path = Path(model_path)
    if not path.is_file():
        raise FileNotFoundError(f"model not found: {path} (see research/advanced_vision/MODELS.md)")
    so = ort.SessionOptions()
    so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    if threads:
        so.intra_op_num_threads = threads
    providers = ["CPUExecutionProvider"]
    if device in {"cuda","cuda_shape"}:
        preload_cuda()
        if device=='cuda': so.add_session_config_entry("session.disable_cpu_ep_fallback", "1")
        so.enable_profiling = True
        proof_dir = Path(os.environ.get("CITYLENS_CUDA_PROOF_DIR", "dataset.local/interactive-debug"))
        proof_dir.mkdir(parents=True, exist_ok=True)
        so.profile_file_prefix = str(proof_dir / (path.stem + "-cuda"))
        providers = [("CUDAExecutionProvider", {"use_tf32": 0})]
    elif device == "tensorrt":
        providers = [
            ("TensorrtExecutionProvider", {"trt_fp16_enable": True}),
            "CUDAExecutionProvider",
            "CPUExecutionProvider",
        ]
    available = set(ort.get_available_providers())
    chosen = [p for p in providers if (p[0] if isinstance(p, tuple) else p) in available]
    if device != "cpu" and not any((p[0] if isinstance(p, tuple) else p) != "CPUExecutionProvider" for p in chosen):
        raise RuntimeError(f"device={device} requested but ONNX Runtime only has {sorted(available)}")
    session = ort.InferenceSession(str(path), sess_options=so, providers=chosen)
    session.disable_fallback()
    if device in {"cuda","cuda_shape"} and session.get_providers()[0] != "CUDAExecutionProvider":
        raise RuntimeError(f"CUDA session creation fell back: {session.get_providers()}")
    session._needs_cuda_proof = device in {"cuda","cuda_shape"}
    session._allow_cpu_shapes = device=='cuda_shape'
    return session


def _static_hw(session: ort.InferenceSession) -> tuple[int | None, int | None, bool]:
    shape = session.get_inputs()[0].shape
    h, w = shape[2], shape[3]
    batch_dynamic = not isinstance(shape[0], int)
    return (h if isinstance(h, int) else None, w if isinstance(w, int) else None, batch_dynamic)


@dataclass
class DetectorInfo:
    name: str
    input_size: tuple[int, int]  # (h, w) actually fed to the network
    batch_dynamic: bool


class YoloxDetector:
    """Megvii YOLOX ONNX (raw head output, decode done here).

    Pre-processing follows YOLOX: BGR, 0..255 float, letterbox to the top-left corner,
    padding value 114, no mean/std normalisation.
    """

    def __init__(self, model_path, input_size=None, threads=None, device="cpu", fp16=False, umbrella_proxy=False):
        """input_size: int (square) or [h, w]; multiples of 32. Needs a dynamic-shape model
        (tools/make_dynamic_yolox.py) unless it equals the model's static size."""
        self.session = make_session(model_path, threads, device)
        h, w, batch_dyn = _static_hw(self.session)
        if input_size is None:
            hw = (h or 640, w or 640)
        elif isinstance(input_size, int):
            hw = (input_size, input_size)
        else:
            hw = (int(input_size[0]), int(input_size[1]))
        if hw[0] % 32 or hw[1] % 32:
            raise ValueError(f"YOLOX input {hw} must be a multiple of 32")
        if h is not None and (h, w) != hw:
            raise ValueError(f"{model_path} has a fixed input {h}x{w}; run tools/make_dynamic_yolox.py for {hw}")
        self.info = DetectorInfo(Path(model_path).stem, hw, batch_dyn)
        self.input_name = self.session.get_inputs()[0].name
        self.dtype = np.float16 if fp16 else np.float32

        self.max_batch = 1
        self.umbrella_proxy = umbrella_proxy
        self.max_batch: int | None = None  # None = all windows of a frame in one batch (dynamic models)
        self._grids: dict[tuple[int, int], tuple[np.ndarray, np.ndarray]] = {}

    def _grid(self, h: int, w: int):
        key = (h, w)
        if key not in self._grids:
            grids, strides = [], []
            for s in (8, 16, 32):
                gh, gw = h // s, w // s
                yv, xv = np.meshgrid(np.arange(gh), np.arange(gw), indexing="ij")
                grids.append(np.stack((xv, yv), 2).reshape(-1, 2))
                strides.append(np.full((gh * gw, 1), s))
            self._grids[key] = (np.concatenate(grids).astype(np.float32), np.concatenate(strides).astype(np.float32))
        return self._grids[key]

    def _prep(self, img: np.ndarray) -> tuple[np.ndarray, float]:
        h_in, w_in = self.info.input_size
        r = min(h_in / img.shape[0], w_in / img.shape[1])
        nh, nw = int(round(img.shape[0] * r)), int(round(img.shape[1] * r))
        canvas = np.full((h_in, w_in, 3), 114, np.uint8)
        interp = cv2.INTER_LINEAR if r > 1 else cv2.INTER_AREA
        canvas[:nh, :nw] = cv2.resize(img, (nw, nh), interpolation=interp)
        return canvas.transpose(2, 0, 1).astype(self.dtype), r

    def __call__(self, images: list[np.ndarray], conf: float) -> list[Detections]:
        if not images:
            return []
        prepped = [self._prep(im) for im in images]
        if self.info.batch_dynamic:
            step = self.max_batch or len(images)
            chunks = [list(range(k, min(k + step, len(images)))) for k in range(0, len(images), step)]
        else:
            chunks = [[i] for i in range(len(images))]
        out: list[Detections] = [Detections.empty()] * len(images)
        h_in, w_in = self.info.input_size
        grid, stride = self._grid(h_in, w_in)
        for idx in chunks:
            batch = np.stack([prepped[i][0] for i in idx])
            raw = self.session.run(None, {self.input_name: batch})[0].astype(np.float32)
            verify_cuda_execution(self.session)
            for j, i in enumerate(idx):
                out[i] = self._post(raw[j], grid, stride, prepped[i][1], conf, self.umbrella_proxy)
        return out

    @staticmethod
    def _post(raw, grid, stride, ratio, conf, umbrella=False) -> Detections:
        obj = raw[:, 4]
        keep_idx = _COCO_KEEP_U if umbrella else _COCO_KEEP
        cls_scores = raw[:, 5:][:, keep_idx] * obj[:, None]
        best = cls_scores.argmax(1)
        score = cls_scores[np.arange(len(best)), best]
        keep = score >= conf
        if not keep.any():
            return Detections.empty()
        r, g, s = raw[keep], grid[keep], stride[keep]
        xy = (r[:, :2] + g) * s
        wh = np.exp(np.clip(r[:, 2:4], -10, 10)) * s
        boxes = np.concatenate([xy - wh / 2, xy + wh / 2], 1) / ratio
        classes = _COCO_LUT[keep_idx[best[keep]]]
        return Detections(boxes.astype(np.float32), score[keep].astype(np.float32), classes.astype(np.int32))


class DetrDetector:
    """RT-DETR family ONNX (D-FINE / RT-DETRv2 / DEIM export with built-in post-processor).

    Expected graph: inputs `images` (N,3,H,W RGB 0..1, plain resize, no letterbox) and
    `orig_target_sizes` (N,2 int64 [w,h]); outputs labels (N,Q), boxes (N,Q,4 xyxy in
    orig pixels), scores (N,Q). Labels are COCO-80 indices (remap_mscoco_category=False).
    """

    def __init__(self, model_path, input_size: int = 640, threads=None, device="cpu", fp16=False):
        self.session = make_session(model_path, threads, device)
        h, w, batch_dyn = _static_hw(self.session)
        size = h or input_size
        self.info = DetectorInfo(Path(model_path).stem, (size, size), batch_dyn)
        names = [i.name for i in self.session.get_inputs()]
        if "images" not in names or "orig_target_sizes" not in names:
            raise ValueError(f"unexpected DETR inputs {names}")
        self.dtype = np.float16 if fp16 else np.float32
        self.max_batch = 1

    def __call__(self, images: list[np.ndarray], conf: float) -> list[Detections]:
        if not images:
            return []
        h_in, w_in = self.info.input_size
        step = self.max_batch if self.info.batch_dynamic else 1
        chunks = [list(range(i,min(i+step,len(images)))) for i in range(0,len(images),step)]
        out: list[Detections] = [Detections.empty()] * len(images)
        for idx in chunks:
            batch = np.stack(
                [
                    cv2.cvtColor(
                        cv2.resize(images[i], (w_in, h_in), interpolation=cv2.INTER_LINEAR), cv2.COLOR_BGR2RGB
                    ).transpose(2, 0, 1)
                    for i in idx
                ]
            ).astype(self.dtype) / 255.0
            sizes = np.array([[images[i].shape[1], images[i].shape[0]] for i in idx], np.int64)
            labels, boxes, scores = self.session.run(None, {"images": batch, "orig_target_sizes": sizes})
            verify_cuda_execution(self.session)
            for j, i in enumerate(idx):
                lab = labels[j].astype(np.int64)
                ok = (scores[j] >= conf) & (lab >= 0) & (lab < _COCO_LUT.size)
                cl = _COCO_LUT[np.clip(lab, 0, _COCO_LUT.size - 1)]
                ok &= cl >= 0
                out[i] = Detections(boxes[j][ok].astype(np.float32), scores[j][ok].astype(np.float32), cl[ok])
        return out


def load_detector(spec: dict, models_dir: str | Path, threads: int | None = None):
    """spec: {"family": "yolox"|"detr", "file": "...onnx", "input_size": int, "device": ..., "fp16": bool}"""
    models_dir = Path(os.environ.get("CITYLENS_MODELS_DIR", models_dir))
    family = spec["family"]
    kwargs = dict(
        input_size=spec.get("input_size"),
        threads=threads,
        device=spec.get("device", "cpu"),
        fp16=bool(spec.get("fp16", False)),
    )
    if family == "yolox":
        kwargs["umbrella_proxy"] = bool(spec.get("umbrella_proxy", False))
    path = models_dir / spec["file"]
    if family == "yolox":
        det = YoloxDetector(path, **kwargs)
        det.max_batch = spec.get("max_batch")  # None = whole frame in one batch
        return det
    if family == "detr":
        kwargs["input_size"] = kwargs["input_size"] or 640
        return DetrDetector(path, **kwargs)
    raise ValueError(f"unknown detector family {family!r}")
