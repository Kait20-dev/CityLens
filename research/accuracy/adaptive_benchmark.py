"""Compare fixed and adaptive inference on identical recordings."""

import argparse
import json
import os
import shutil
import subprocess
from contextlib import contextmanager
from pathlib import Path

from tracking import run


def plot(path, results, folder):
    import matplotlib.pyplot as plt

    fig, axis = plt.subplots(figsize=(8, 3.2), layout="constrained")
    for result in results:
        name = result["variant"]
        with (folder / name / "tracks.jsonl").open() as stream:
            frames = [json.loads(line) for line in stream]
        elapsed = [frame["time_s"] for frame in frames]
        axis.step(
            elapsed,
            [frame["target_inference_fps"] for frame in frames],
            where="post",
            label=f"{name} target",
        )
        bins = list(range(int(elapsed[-1]) + 1))
        counts = [0] * len(bins)
        for t in elapsed:
            counts[int(t)] += 1
        # The last window may be shorter than one second.
        axis.step(
            bins[:-1],
            counts[:-1],
            where="post",
            linestyle=":",
            label=f"{name} calls / second",
        )
    axis.set(xlabel="Recording time (s)", ylabel="Inference FPS", ylim=(0, None))
    axis.legend(fontsize="small", ncol=2)
    fig.savefig(path)
    plt.close(fig)


def gpu_info():
    if not shutil.which("nvidia-smi"):
        return None
    result = subprocess.run(
        [
            "nvidia-smi",
            "--query-gpu=name,driver_version,memory.total",
            "--format=csv,noheader,nounits",
        ],
        capture_output=True,
        check=False,
        text=True,
        timeout=10,
    )
    return result.stdout.strip().splitlines() if result.returncode == 0 else None


@contextmanager
def observe_gpu(path, enabled):
    if not enabled:
        yield
        return
    with (
        path.open("x") as stream,
        subprocess.Popen(
            [
                "nvidia-smi",
                "--query-gpu=timestamp,uuid,utilization.gpu,memory.used",
                "--format=csv,noheader,nounits",
                "--loop-ms=500",
            ],
            stdout=stream,
            stderr=subprocess.DEVNULL,
        ) as monitor,
    ):
        try:
            yield
        finally:
            monitor.terminate()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--engine", required=True)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--device", default="cpu", choices=["cpu", "cuda"])
    parser.add_argument("--timeout", type=int, default=1800)
    parser.add_argument(
        "--fixed-fps", type=float, help="Override the fixed baseline FPS only"
    )
    parser.add_argument("--reuse", action="store_true")
    parser.add_argument(
        "--debug-video",
        action="store_true",
        help="Write overlays in a separate pass; exclude encoding from timings",
    )
    parser.add_argument("--plot", action="store_true", help="Requires matplotlib")
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    records = json.loads(args.plan.read_text())
    devices = gpu_info() if args.device == "cuda" else None
    report = {"gpu_devices": devices, "pairs": []}
    failed = False
    for scene in records:
        name = f"scene-{scene['scene']:02}"
        args.output = output / name
        config = {**scene["config"], "analyze_visibility": True}
        for key in ("adaptive", "debug_output", "trace_output"):
            config.pop(key, None)
        args.output.mkdir(parents=True, exist_ok=True)
        results = []
        baseline = {}
        if args.fixed_fps is not None:
            baseline["target_fps"] = args.fixed_fps
        for variant, settings in (
            ("fixed", baseline),
            ("adaptive", {"adaptive": scene.get("adaptive", {})}),
        ):
            with observe_gpu(
                args.output / f"{variant}-gpu.csv", bool(devices) and not args.reuse
            ):
                result = run(args, scene, {**config, **settings}, variant, args.model)
            results.append({"variant": variant, **result})
            if result["status"] != "processed":
                failed = True
                continue
            if args.debug_video:
                variant_config = args.output / variant / "engine.local.json"
                debug = json.loads(variant_config.read_text())
                debug["cameras"][0].pop("trace_output")
                video = args.output / variant / "visibility.mp4"
                debug["cameras"][0]["debug_output"] = str(video)
                path = variant_config.with_name("debug.local.json")
                path.write_text(json.dumps(debug))
                if not video.exists():
                    subprocess.run(
                        [args.engine, str(path)],
                        check=True,
                        timeout=args.timeout,
                        stdout=subprocess.DEVNULL,
                        env={**os.environ, "CITYLENS_BACKEND_URL": ""},
                    )
        pair = {"scene": scene["scene"], "split": scene["split"], "variants": results}
        if all(r["status"] == "processed" for r in results):
            fixed, adaptive = (r["engine"] for r in results)
            if fixed["frames_read"] != adaptive["frames_read"]:
                raise RuntimeError(f"Different input window in {name}")
            pair["inference_calls_saved_fraction"] = (
                1 - adaptive["processed_frames"] / fixed["processed_frames"]
            )
            pair["wall_time_saved_fraction"] = (
                1 - adaptive["wall_seconds"] / fixed["wall_seconds"]
            )
            if args.plot:
                plot(args.output / "inference-fps.png", results, args.output)
        report["pairs"].append(pair)
        (output / "comparison.json").write_text(
            json.dumps(report, indent=2, allow_nan=False) + "\n"
        )
        print(name, pair.get("inference_calls_saved_fraction"), flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
