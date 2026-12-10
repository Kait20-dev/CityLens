#!/usr/bin/env python3
"""Export a D-FINE checkpoint (Apache-2.0, github.com/Peterande/D-FINE) to ONNX for DetrDetector.

Differences from upstream tools/deployment/export_onnx.py:
  * labels are COCO-80 indices (remap_mscoco_category=False), as DetrDetector expects;
  * the input resolution is a parameter: the decoder anchors are generated for a fixed
    eval_spatial_size, so each resolution is a separate ONNX file;
  * dynamic batch is kept so tiles of one frame run as one batch.

Usage:
  python export_dfine.py --repo /path/to/D-FINE \
      --config configs/dfine/objects365/dfine_hgnetv2_m_obj2coco.yml \
      --weights dfine_m_obj2coco.pth --size 640 --out dfine_m_obj2coco_640.onnx
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--config", required=True)
    ap.add_argument("--weights", required=True)
    ap.add_argument("--size", type=int, default=640)
    ap.add_argument("--out", required=True)
    ap.add_argument("--opset", type=int, default=17)
    args = ap.parse_args()

    repo = Path(args.repo).resolve()
    sys.path.insert(0, str(repo))
    import torch
    import torch.nn as nn
    from src.core import YAMLConfig

    cfg = YAMLConfig(str(repo / args.config) if not Path(args.config).is_absolute() else args.config)
    cfg.yaml_cfg["eval_spatial_size"] = [args.size, args.size]
    cfg.yaml_cfg["remap_mscoco_category"] = False
    if "HGNetv2" in cfg.yaml_cfg:
        cfg.yaml_cfg["HGNetv2"]["pretrained"] = False
    for key in ("DFINETransformer", "RTDETRTransformerv2"):
        if key in cfg.yaml_cfg:
            cfg.yaml_cfg[key]["eval_spatial_size"] = [args.size, args.size]
    if "DFINEPostProcessor" in cfg.yaml_cfg:
        cfg.yaml_cfg["DFINEPostProcessor"]["remap_mscoco_category"] = False

    # weights_only=True: the checkpoint is data, it must not execute code on load
    ckpt = torch.load(args.weights, map_location="cpu", weights_only=True)
    state = ckpt["ema"]["module"] if "ema" in ckpt else ckpt["model"]
    cfg.model.load_state_dict(state)

    class Deploy(nn.Module):
        def __init__(self):
            super().__init__()
            self.model = cfg.model.deploy()
            self.post = cfg.postprocessor.deploy()

        def forward(self, images, orig_target_sizes):
            return self.post(self.model(images), orig_target_sizes)

    model = Deploy().eval()
    assert not getattr(model.post, "remap_mscoco_category", False), "label remap must be off"
    data = torch.rand(1, 3, args.size, args.size)
    size = torch.tensor([[args.size, args.size]])
    with torch.no_grad():
        model(data, size)
        torch.onnx.export(
            model,
            (data, size),
            args.out,
            input_names=["images", "orig_target_sizes"],
            output_names=["labels", "boxes", "scores"],
            dynamic_axes={"images": {0: "N"}, "orig_target_sizes": {0: "N"}},
            opset_version=args.opset,
            do_constant_folding=True,
            dynamo=False,
        )
    print("exported", args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
