#!/usr/bin/env python3
"""Make an official YOLOX ONNX (release 0.1.1rc0) accept dynamic batch and input size.

The released graphs are fully convolutional; only the three head Reshape nodes hard-code
batch=1 ([1, 85, -1]) and the I/O shapes are static. We rewrite the Reshape target to
[0, 85, -1] (0 = copy the batch dim) and declare N/H/W symbolic. Weights are untouched;
the script verifies numerically that batch-1 output at the native size is unchanged.

H and W must be multiples of 32.
"""

from __future__ import annotations

import argparse
import sys

import numpy as np
import onnx
import onnxruntime as ort
from onnx import numpy_helper


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("dst")
    args = ap.parse_args()

    m = onnx.load(args.src)
    inits = {i.name: i for i in m.graph.initializer}
    native = [d.dim_value for d in m.graph.input[0].type.tensor_type.shape.dim]
    patched = 0
    for n in m.graph.node:
        if n.op_type == "Reshape" and n.input[1] in inits:
            t = inits[n.input[1]]
            arr = numpy_helper.to_array(t)
            if arr.tolist()[:1] == [1] and arr.size == 3:
                arr = arr.copy()
                arr[0] = 0
                t.CopyFrom(numpy_helper.from_array(arr, t.name))
                patched += 1
    if patched != 3:
        print(f"expected 3 head reshapes, patched {patched}; refusing to write", file=sys.stderr)
        return 1
    inp = m.graph.input[0].type.tensor_type.shape.dim
    for d, name in zip(inp, ("N", None, "H", "W")):
        if name:
            d.ClearField("dim_value")
            d.dim_param = name
    out = m.graph.output[0].type.tensor_type.shape.dim
    out[0].ClearField("dim_value")
    out[0].dim_param = "N"
    out[1].ClearField("dim_value")
    out[1].dim_param = "A"
    del m.graph.value_info[:]  # stale static shapes
    onnx.checker.check_model(m)
    onnx.save(m, args.dst)

    # numerical check against the original graph
    rng = np.random.default_rng(0)
    x = rng.uniform(0, 255, (1, 3, native[2], native[3])).astype(np.float32)
    a = ort.InferenceSession(args.src, providers=["CPUExecutionProvider"]).run(None, {"images": x})[0]
    s = ort.InferenceSession(args.dst, providers=["CPUExecutionProvider"])
    b = s.run(None, {"images": x})[0]
    err = float(np.abs(a - b).max())
    x2 = np.concatenate([x, x[:, :, : native[2] // 2 * 2]], 0)
    b2 = s.run(None, {"images": x2})[0]
    big = s.run(None, {"images": rng.uniform(0, 255, (1, 3, 960, 1280)).astype(np.float32)})[0]
    print(f"max abs diff {err:.2e}; batch2 {b2.shape}; 960x1280 -> {big.shape}")
    if err > 1e-3 or not np.allclose(b2[0], b[0], atol=1e-3):
        print("numerical check failed", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
