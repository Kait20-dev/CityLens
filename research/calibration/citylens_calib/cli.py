"""Command line interface.

    python -m citylens_calib calibrate --frames VIDEO_OR_DIR --tracks tracks.jsonl \
        --region-mask mask.png --camera-id cam-1 --zone-id zone-1 --out OUT
    python -m citylens_calib measure --calibration OUT/calibration.json --region-json region.json
    python -m citylens_calib synth --out OUT --seed 3
    python -m citylens_calib evaluate --out OUT [--quick]
    python -m citylens_calib scenes --manifest manifest.json --tracks DIR --masks DIR --out OUT

All paths are arguments; nothing is read from fixed locations. Reference dimensions
(e.g. the organisers' spreadsheet) are never an input of calibration.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import cv2 as cv
import numpy as np

from .camera import Camera
from .export import geometry_contract, validate_geometry, write_json
from .lines import background, extract_segments
from .measure import Region, mask_to_regions, measure
from .observations import Observations, load_tracks_jsonl, write_tracks_jsonl
from .pipeline import Settings, calibrate
from .synthetic import SceneConfig, make_scene
from .viz import birdseye, overlay, save

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp"}


def read_frames(source: Path, count: int = 15) -> list[np.ndarray]:
    if source.is_dir():
        files = sorted(p for p in source.iterdir() if p.suffix.lower() in IMAGE_SUFFIXES)
        frames = [cv.imread(str(p)) for p in files[:: max(1, len(files) // count)][:count]]
    elif source.suffix.lower() in IMAGE_SUFFIXES:
        frames = [cv.imread(str(source))]
    else:
        capture = cv.VideoCapture(str(source))
        try:
            total = int(capture.get(cv.CAP_PROP_FRAME_COUNT))
            frames = []
            for index in np.linspace(0, max(total - 1, 0), count).astype(int):
                capture.set(cv.CAP_PROP_POS_FRAMES, int(index))
                ok, frame = capture.read()
                if ok:
                    frames.append(frame)
        finally:
            capture.release()
    frames = [f for f in frames if f is not None]
    if not frames:
        raise ValueError(f"no readable frames in {source.name}")
    return frames


def load_regions(args, size: tuple[int, int]) -> tuple[list[Region], np.ndarray]:
    w, h = size
    if args.region_mask:
        mask = cv.imread(str(args.region_mask), cv.IMREAD_GRAYSCALE)
        if mask is None:
            raise ValueError("cannot read region mask")
        if mask.shape[::-1] != size:
            mask = cv.resize(mask, size, interpolation=cv.INTER_NEAREST)
        regions = mask_to_regions(mask > 127)
    else:
        data = json.loads(Path(args.region_json).read_text(encoding="utf-8"))
        scale = np.array([w - 1, h - 1], float)
        regions = [Region(np.asarray(data["outer"], float) * scale,
                          tuple(np.asarray(hole, float) * scale for hole in data.get("holes", [])))]
    if getattr(args, "obstacles_mask", None):
        obstacles = cv.imread(str(args.obstacles_mask), cv.IMREAD_GRAYSCALE)
        if obstacles is None:
            raise ValueError("cannot read obstacles mask")
        obstacles = cv.resize(obstacles, size, interpolation=cv.INTER_NEAREST) > 127
        # Subtract in raster space, so obstacles outside the region or straddling its border
        # remove exactly the overlapping part (never more, never twice).
        usable = np.zeros((h, w), np.uint8)
        for region in regions:
            cv.fillPoly(usable, [np.rint(region.outer).astype(np.int32)], 1)
            for hole in region.holes:
                cv.fillPoly(usable, [np.rint(hole).astype(np.int32)], 0)
        regions = mask_to_regions((usable > 0) & ~obstacles)
    if not regions:
        raise ValueError("region is empty")
    outline = max(regions, key=lambda r: cv.contourArea(r.outer.astype(np.float32))).outer
    return regions, outline


def parse_axis(text: str | None, size: tuple[int, int]) -> np.ndarray | None:
    if not text:
        return None
    values = [float(v) for v in text.split(",")]
    if len(values) != 4:
        raise ValueError("--axis expects x1,y1,x2,y2 in normalised frame coordinates")
    return np.array(values, float).reshape(2, 2) * (np.array(size, float) - 1)


def run_calibration(frames, boxes, regions, outline, axis, out: Path, *, camera_id: str, zone_id: str,
                    space_type: str, settings: Settings, synthetic: bool = False) -> dict:
    size = (frames[0].shape[1], frames[0].shape[0])
    still = background(frames)
    obs = Observations(size, boxes, extract_segments(still))
    report = calibrate(obs, regions, axis, settings=settings)
    report["synthetic"] = synthetic
    geometry = geometry_contract(report, camera_id=camera_id, zone_id=zone_id, space_type=space_type,
                                 polygon_px=outline, image_size=size)
    errors = validate_geometry(geometry)
    report["contract_validation"] = errors or "ok"
    out.mkdir(parents=True, exist_ok=True)
    write_json(out / "calibration.json", report)
    write_json(out / "geometry.json", geometry)
    save(out / "overlay.jpg", overlay(still, report, regions, report["_people"], report["_families"], axis))
    if report.get("_camera") is not None:
        try:
            save(out / "birdseye.jpg", birdseye(still, report["_camera"], regions))
        except (ValueError, cv.error):
            pass
    return report


def cmd_calibrate(args) -> int:
    frames = read_frames(args.frames)
    size = (frames[0].shape[1], frames[0].shape[0])
    boxes = load_tracks_jsonl(args.tracks, size) if args.tracks else []
    regions, outline = load_regions(args, size)
    report = run_calibration(frames, boxes, regions, outline, parse_axis(args.axis, size), args.out,
                             camera_id=args.camera_id, zone_id=args.zone_id, space_type=args.space_type,
                             settings=Settings(bootstrap=args.bootstrap, seed=args.seed))
    print(_summary(report))
    return 0


def cmd_measure(args) -> int:
    report = json.loads(Path(args.calibration).read_text(encoding="utf-8"))
    if not report.get("camera"):
        print("calibration unavailable: " + str(report.get("reason")))
        return 2
    c = report["camera"]
    size = tuple(c["image_size_px"])
    cam = Camera(c["focal_px"], np.radians(c["tilt_deg"]), np.radians(c["roll_deg"]), c["height_m"],
                 c["principal_point_px"][0], c["principal_point_px"][1], *size)
    regions, _ = load_regions(args, size)
    result = measure(cam, regions, parse_axis(args.axis, size))
    # Ranges scale with the calibration's own relative ranges (same scale and orientation uncertainty
    # dominate); this is an approximation documented in the README.
    rel = {k: [lo / report["dimensions"][k], hi / report["dimensions"][k]] for k, (lo, hi) in report["ranges"].items()}
    result["approximate_ranges"] = {k: [result[k] * rel[k][0], result[k] * rel[k][1]] for k in rel}
    print(json.dumps(result, indent=2))
    return 0


def cmd_synth(args) -> int:
    config = SceneConfig(seed=args.seed, tilt_deg=args.tilt, camera_height_m=args.height,
                         focal_fraction=args.focal, people=args.people, vehicles=args.vehicles)
    scene = make_scene(config)
    out = args.out
    out.mkdir(parents=True, exist_ok=True)
    cv.imwrite(str(out / "frame.png"), scene.image)
    size = (config.width, config.height)
    write_tracks_jsonl(out / "tracks.jsonl", scene.boxes, size)
    scale = np.array(size, float) - 1
    write_json(out / "region.json", {"synthetic": True, "outer": scene.space_image / scale,
                                     "holes": [o / scale for o in scene.obstacles_image],
                                     "axis": (scene.axis_image / scale).ravel()})
    write_json(out / "truth.json", {**scene.truth, "camera": scene.camera.to_dict(),
                                    "note": "SYNTHETIC scene - not a measurement"})
    print(f"synthetic scene written to {out}")
    return 0


def cmd_evaluate(args) -> int:
    from .evaluate import run_sweep
    run_sweep(args.out, quick=args.quick, bootstrap=args.bootstrap)
    return 0


def cmd_scenes(args) -> int:
    """Batch over the real dataset manifest (same layout as research/dataset)."""
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    root = Path(args.video_root or manifest.get("root", "."))
    rows = []
    for scene in manifest["scenes"]:
        number = int(scene["id"])
        out = args.out / f"scene-{number:02}"
        row = {"scene": number, "camera_id": scene.get("camera_id")}
        try:
            frames = read_frames(root / scene["video"])
            size = (frames[0].shape[1], frames[0].shape[0])
            tracks = args.tracks / args.tracks_pattern.format(scene=number)
            boxes = load_tracks_jsonl(tracks, size) if tracks.exists() else []
            mask_args = argparse.Namespace(region_mask=args.masks / args.mask_pattern.format(scene=number),
                                           region_json=None, obstacles_mask=None)
            regions, outline = load_regions(mask_args, size)
            report = run_calibration(frames, boxes, regions, outline, None, out,
                                     camera_id=str(scene.get("camera_id", number)), zone_id=f"scene-{number:02}",
                                     space_type=scene.get("space_type", "other"),
                                     settings=Settings(bootstrap=args.bootstrap))
            row.update(status=report["status"], method=report["method"], dimensions=report["dimensions"],
                       ranges=report["ranges"], reason=report.get("reason"), notes=report.get("notes"),
                       references=report["references"], tracks_found=tracks.exists())
        except (ValueError, OSError, KeyError, cv.error) as error:
            row.update(status="failed", reason=str(error))
        rows.append(row)
        print(number, row["status"], row.get("reason") or "", flush=True)
    write_json(args.out / "scenes.json", rows)
    return 0


def _summary(report: dict) -> str:
    dims = report["dimensions"]
    if report["status"] == "unavailable":
        return f"unavailable: {report.get('reason')}"
    r = report["ranges"]
    return (f"{report['status']} via {report['method']}: length {dims['length_m']:.1f} m "
            f"[{r['length_m'][0]:.1f}-{r['length_m'][1]:.1f}], width {dims['width_m']:.2f} m "
            f"[{r['width_m'][0]:.2f}-{r['width_m'][1]:.2f}], area {dims['area_m2']:.1f} m2 "
            f"[{r['area_m2'][0]:.1f}-{r['area_m2'][1]:.1f}]")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="citylens_calib", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    def region_options(p):
        group = p.add_mutually_exclusive_group(required=True)
        group.add_argument("--region-mask", type=Path, help="binary mask of the usable space")
        group.add_argument("--region-json", type=Path, help='{"outer": [[x,y],...], "holes": [...]} normalised')
        p.add_argument("--obstacles-mask", type=Path, help="permanent obstacles to subtract")
        p.add_argument("--axis", help="x1,y1,x2,y2 normalised: longitudinal axis of the space")

    p = sub.add_parser("calibrate", help="calibrate one camera and measure its space")
    p.add_argument("--frames", type=Path, required=True, help="video file, image, or folder of frames")
    p.add_argument("--tracks", type=Path, help="CityLens tracks.jsonl")
    region_options(p)
    p.add_argument("--camera-id", default="camera")
    p.add_argument("--zone-id", default="zone")
    p.add_argument("--space-type", default="other", choices=["sidewalk", "crosswalk", "pedestrian_zone", "other"])
    p.add_argument("--bootstrap", type=int, default=30)
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--out", type=Path, required=True)
    p.set_defaults(func=cmd_calibrate)

    p = sub.add_parser("measure", help="measure another polygon with a saved calibration")
    p.add_argument("--calibration", type=Path, required=True)
    region_options(p)
    p.set_defaults(func=cmd_measure)

    p = sub.add_parser("synth", help="write a SYNTHETIC scene (frame, tracks, region, truth)")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--tilt", type=float, default=25.0)
    p.add_argument("--height", type=float, default=6.0)
    p.add_argument("--focal", type=float, default=1.1, help="focal length / image width")
    p.add_argument("--people", type=int, default=40)
    p.add_argument("--vehicles", type=int, default=8)
    p.set_defaults(func=cmd_synth)

    p = sub.add_parser("evaluate", help="synthetic accuracy sweep")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--quick", action="store_true")
    p.add_argument("--bootstrap", type=int, default=20)
    p.set_defaults(func=cmd_evaluate)

    p = sub.add_parser("scenes", help="batch over a dataset manifest")
    p.add_argument("--manifest", type=Path, required=True)
    p.add_argument("--video-root", type=Path, help="overrides manifest root")
    p.add_argument("--tracks", type=Path, required=True)
    p.add_argument("--tracks-pattern", default="scene-{scene:02}-roi-10/tracks.jsonl")
    p.add_argument("--masks", type=Path, required=True)
    p.add_argument("--mask-pattern", default="scene-{scene:02}/auto-occupancy-mask.png")
    p.add_argument("--bootstrap", type=int, default=30)
    p.add_argument("--out", type=Path, required=True)
    p.set_defaults(func=cmd_scenes)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
