"""GPU runtime preparation for ONNX Runtime (CUDA / TensorRT DLLs, TensorRT engine cache).

The engine's detector factory is used unchanged; it only receives `device`. This
module makes the pip-installed CUDA/cuDNN/TensorRT libraries loadable and turns on
ONNX Runtime's TensorRT engine cache through its documented environment variables,
so the FP16 engine is built once (minutes) and reused on every restart.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

log = logging.getLogger(__name__)


def prepare(device: str, cache_dir: Path) -> None:
    import onnxruntime as ort

    if device not in {"cuda", "cuda_shape", "tensorrt"}:
        return
    if hasattr(ort, "preload_dlls"):
        ort.preload_dlls(directory="")  # CUDA runtime, cuBLAS, cuDNN from the nvidia-* wheels
    if device != "tensorrt":
        return
    import importlib.util

    spec = importlib.util.find_spec("tensorrt_libs")  # pip package tensorrt-cu13 10.x
    libs = Path(list(spec.submodule_search_locations)[0]) if spec and spec.submodule_search_locations else None
    if libs is not None:
        os.environ["PATH"] = str(libs) + os.pathsep + os.environ.get("PATH", "")
        if hasattr(os, "add_dll_directory"):
            os.add_dll_directory(str(libs))
    log.info("TensorRT libraries: %s", libs or "system PATH")


def attach_trt_cache(detector, model_path: Path, cache_dir: Path, max_batch: int, input_hw: tuple[int, int]) -> None:
    """Replace the detector's TensorRT session by an identical one (FP16, same fallback chain)
    plus an engine/timing cache and a fixed optimisation profile. ONNX Runtime builds TensorRT
    engines lazily on the first run, so the replaced session never built anything.
    The engine factory itself is not modified."""
    import onnxruntime as ort

    sess = getattr(detector, "session", None)
    if sess is None or sess.get_providers()[0] != "TensorrtExecutionProvider":
        return
    cache_dir.mkdir(parents=True, exist_ok=True)
    name = sess.get_inputs()[0].name
    h, w = input_hw
    shape = f"{name}:{max_batch}x3x{h}x{w}"
    trt = {
        "trt_fp16_enable": True,
        "trt_engine_cache_enable": True,
        "trt_engine_cache_path": str(cache_dir),
        "trt_timing_cache_enable": True,
        "trt_timing_cache_path": str(cache_dir),
        "trt_profile_min_shapes": f"{name}:1x3x{h}x{w}",
        "trt_profile_opt_shapes": shape,
        "trt_profile_max_shapes": shape,
    }
    so = ort.SessionOptions()
    so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    new = ort.InferenceSession(str(model_path), sess_options=so,
                               providers=[("TensorrtExecutionProvider", trt), "CUDAExecutionProvider",
                                          "CPUExecutionProvider"])
    if new.get_providers()[0] != "TensorrtExecutionProvider":
        raise RuntimeError(f"TensorRT session fell back: {new.get_providers()}")
    new._needs_cuda_proof = False
    detector.session = new
    log.info("TensorRT FP16 engine cache: %s (profile up to batch %d)", cache_dir, max_batch)
