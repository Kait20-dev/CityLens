"""Run a local Vision batch and compare only explicitly verified scopes and windows."""

import argparse
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess

from inventory import digest, write_json


METRICS = {
    "length": ("length_m", "length_m"),
    "width": ("width_m", "width_m"),
    "people": ("people_15min", "crossings"),
}


def error_pair(reference, measured):
    if reference is None or measured is None:
        return None, None
    absolute = abs(measured-reference)
    return absolute, absolute / abs(reference) if reference else None


def aggregate(rows, metric):
    pairs = [(r[f"reference_{metric}"], r[f"measured_{metric}"]) for r in rows
             if r[f"{metric}_comparable"]]
    if not pairs:
        return {"n": 0, "mae": None, "rmse": None, "wape": None}
    differences = [abs(reference-measured) for reference, measured in pairs]
    total = sum(abs(reference) for reference, _ in pairs)
    return {"n": len(pairs), "mae": sum(differences) / len(pairs),
            "rmse": math.sqrt(sum(d*d for d in differences) / len(pairs)),
            "wape": sum(differences) / total if total else None}


def build_config(scene, record, model, args):
    camera = record["camera"]
    view = {"inference_view": args.inference_view} if args.inference_view != "full" else {}
    return {
        "worker": {"id": "dataset-benchmark", "backend_url": ""},
        "detector": {"model": str(model), "device": args.device, "threads": args.threads,
                     "fallback_cpu": args.fallback_cpu, "confidence": .25},
        "cameras": [{**view, "id": camera["id"], "source": camera["source"], "zones": record["zones"],
                     "max_frames": min(round(args.duration*scene["fps"]),
                                       round(scene["duration_seconds"]*scene["fps"])),
                     "target_fps": args.fps, "new_track_confidence": .32,
                     "lost_seconds": max(.8, 2/args.fps), "allow_unknown_visibility": True,
                     "report_seconds": 1.0, "line_deadband": .006}],
    }


def run_engine(scene, camera, model, args):
    destination = args.output / f"scene-{scene['id']:02}"
    destination.mkdir(parents=True, exist_ok=True)
    config_path = (destination / "vision.local.json").resolve()
    config = build_config(scene, camera, model, args)
    if args.reuse:
        try:
            if json.loads(config_path.read_text()) != config:
                raise ValueError("Saved configuration differs from the requested run")
            summary = json.loads((destination/"stdout.jsonl").read_text())
            if summary["processed_frames"] > 0:
                return summary, None
        except (OSError, ValueError, KeyError) as exc:
            return {}, f"cached_result_unavailable: {exc}"
        return {}, "engine_processed_no_frames"
    write_json(config_path, config)
    env = {**os.environ, "CITYLENS_BACKEND_URL": ""}
    try:
        result = subprocess.run([args.engine, str(config_path)], text=True, capture_output=True,
                                timeout=args.timeout, env=env)
        (destination/"engine.log").write_text(result.stderr, encoding="utf-8")
        (destination/"stdout.jsonl").write_text(result.stdout, encoding="utf-8")
        if result.returncode:
            return {}, f"engine_exit_{result.returncode}"
        summary = json.loads(result.stdout)
        if summary["processed_frames"] <= 0:
            return {}, "engine_processed_no_frames"
        return summary, None
    except subprocess.TimeoutExpired:
        return {}, "engine_timeout"
    except (OSError, ValueError, KeyError) as exc:
        return {}, f"engine_output_error: {exc}"


def benchmark_row(scene, geometry, camera, review, args):
    summary, failure = run_engine(scene, camera, args.model.resolve(), args)
    nominal = min(args.duration, scene["duration_seconds"])
    frames = summary.get("frames_read")
    counts = None
    if summary and any(zone["type"] == "line" for zone in camera["zones"]):
        counts = summary["person_forward_crossings"] + summary["person_backward_crossings"]
    observed_seconds = summary.get("observed_seconds_by_zone", {}).get("control-roi")
    coverage = min(1.0, observed_seconds/nominal) if observed_seconds is not None else None
    row = {
        "id": scene["id"], "camera_id": scene["camera_id"], "split": scene["split"],
        "media_sha256": scene["sha256"], "model_sha256": args.model_sha256,
        "zone_config_sha256": hashlib.sha256(json.dumps(camera["zones"], sort_keys=True).encode()).hexdigest(),
        "space_type": geometry["space_type"],
        "status": "vision_failed" if failure else "processed",
        "vision_failure": failure,
        "geometry_status": geometry["geometry_status"], "geometry_failure": geometry.get("geometry_failure"),
        "calibration_quality": geometry["calibration"]["quality"],
        "calibration_reason": geometry["calibration"].get("reason"),
        "sampling_target_fps": args.fps, "source_fps": scene["fps"], "inference_view": args.inference_view,
        "requested_device": args.device, "actual_device": summary.get("provider"),
        "inference_fps": summary.get("inference_fps"), "latency_ms": summary.get("mean_inference_ms"),
        "frames_read": frames, "frames_inferred": summary.get("processed_frames"),
        "window_start_s": 0, "window_duration_s": nominal,
        "capture_coverage": min(1.0, frames/scene["fps"]/nominal) if frames is not None else None,
        "observed_seconds": observed_seconds, "observation_coverage": coverage,
        "observation_quality_assumption": "degraded_without_visibility_analyzer",
        "person_forward": summary.get("person_forward_crossings") if counts is not None else None,
        "person_backward": summary.get("person_backward_crossings") if counts is not None else None,
        "people_detections": summary.get("people_detections"),
        "max_people_in_control_roi": summary.get("max_people_in_zone"),
        "measured_people": counts, "measured_area_m2": (geometry["geometry"] or {}).get("area_m2"),
        "small_people_sample": geometry.get("vision_sample", {}).get("small_person_detections_lt_32px_at_960"),
    }
    for metric, (reference_key, measured_key) in METRICS.items():
        reference = scene["reference"][reference_key]
        measured = counts if metric == "people" else (geometry["geometry"] or {}).get(measured_key)
        row[f"reference_{metric}"] = reference
        row[f"measured_{metric}"] = measured
        if measured is None:
            reason = "result_unavailable"
        elif not review.get("scope_verified") or not review.get("evidence"):
            reason = "control_scope_or_evidence_unverified"
        elif metric == "people" and (
            review.get("flow_definition") != "bidirectional_person_line_crossing"
            or review.get("reference_start_s") != 0 or review.get("reference_duration_s") != 900
            or nominal != 900 or coverage is None or coverage < .995
        ):
            reason = "interval_definition_or_observation_coverage_mismatch"
        else:
            reason = None
        row[f"{metric}_comparable"] = reason is None
        row[f"{metric}_comparison_exclusion"] = reason
        absolute, relative = error_pair(reference, measured) if reason is None else (None, None)
        row[f"{metric}_absolute_error"] = absolute
        row[f"{metric}_relative_error"] = relative
    return row


def render_report(rows, metrics, total):
    def val(value):
        return "—" if value is None else str(round(value, 3)) if isinstance(value, float) else str(value)

    lines = ["# DriveHack 5.0. Локальный benchmark", "",
             "Ориентиры Excel и результаты алгоритма приведены отдельно. Прочерк означает отсутствие результата "
             "или несопоставимость данных при расчёте ошибки.", "",
             "| Сцена | Эталон длины, м | Расчёт, м | Эталон ширины, м | Расчёт, м | Чел./15 мин по Excel | Пересечения | Окно, с | Покрытие | FPS | мс | EP | Калибровка |",
             "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |"]
    for row in rows:
        keys = ["id", "reference_length", "measured_length", "reference_width", "measured_width",
                "reference_people", "measured_people", "window_duration_s", "observation_coverage",
                "inference_fps", "latency_ms", "actual_device", "calibration_quality"]
        lines.append("| " + " | ".join(val(row[k]) for k in keys) + " |")
    lines.extend(["", "| Метрика | Сопоставимых сцен | MAE | RMSE | WAPE |",
                  "| --- | ---: | ---: | ---: | ---: |"])
    for name, result in metrics.items():
        lines.append("| " + " | ".join(val(x) for x in
                     [name, result["n"], result["mae"], result["rmse"], result["wape"]]) + " |")
    vision = sum(r["status"] == "processed" for r in rows)
    image = sum(r["geometry_status"] != "unavailable" for r in rows)
    metric = sum(r["geometry_status"] == "metric_provisional" for r in rows)
    lines += ["", f"Обработаны Vision {vision}/{total} сцен. Геометрия в координатах кадра есть у {image}/{total}, "
              f"предварительные метрические результаты у {metric}/{total}.", "",
              "При отсутствии доказанного совпадения контрольного участка, 15-минутного окна и определения "
              "потока сравнение с Excel исключено. Значения отклонений и причины исключений есть в JSON и CSV.", "",
              "| Сцена | Сбой Vision | Геометрия | Причина отсутствия калибровки | Причина исключения сравнения потока |",
              "| --- | --- | --- | --- | --- |"]
    for row in rows:
        lines.append("| " + " | ".join(val(x) for x in [row["id"], row["vision_failure"],
                    row["geometry_failure"] or row["geometry_status"], row["calibration_reason"],
                    row["people_comparison_exclusion"]]) + " |")
    return "\n".join(lines)+"\n"



def compare_devices(baseline, candidate):
    old_rows = {row["id"]: row for row in baseline["scenes"]}
    comparisons = []
    for row in candidate:
        old = old_rows.get(row["id"])
        same_inputs = old and all(old[key] == row[key] for key in
            ("window_start_s", "window_duration_s", "sampling_target_fps", "frames_inferred", "media_sha256",
             "model_sha256", "zone_config_sha256")) and old.get("inference_view", "full") == row.get("inference_view", "full")
        verified = bool(same_inputs and old["status"] == row["status"] == "processed"
                        and old["actual_device"] == "CPU" and row["actual_device"] in {"CUDA", "CoreML"}
                        and old["inference_fps"] and row["inference_fps"])
        comparisons.append({"id": row["id"], "baseline_ep": old["actual_device"] if old else None,
                            "candidate_ep": row["actual_device"], "comparable": verified,
                            "inference_throughput_ratio": row["inference_fps"]/old["inference_fps"] if verified else None,
                            "reason": None if verified else "missing_accelerated_run_or_input_mismatch"})
    return comparisons


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("survey", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--engine", required=True, help="Local citylens_vision binary or local wrapper")
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--duration", type=float, default=45)
    parser.add_argument("--fps", type=float, default=2)
    parser.add_argument("--device", choices=["cpu", "cuda", "auto", "coreml"], default="cpu")
    parser.add_argument("--fallback-cpu", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--inference-view", choices=["full","roi","tile"], default="full")
    parser.add_argument("--timeout", type=int, default=1800)
    parser.add_argument("--review", type=Path, help="Local verified comparability notes keyed by scene number")
    parser.add_argument("--compare-to", type=Path, help="CPU benchmark.json for a matched device comparison")
    parser.add_argument("--reuse", action="store_true", help="Recompute reports from matching saved CPU/GPU output")
    parser.add_argument("--scene", type=int, action="append", help="Limit to specific scene numbers")
    args = parser.parse_args()
    args.model_sha256 = digest(args.model)
    if not 1 <= args.duration <= 900 or not .2 <= args.fps <= 120:
        parser.error("duration must be 1–900 s and fps .2–120")
    manifest = json.loads(args.manifest.read_text())
    if args.scene:
        selected = set(args.scene)
        manifest["scenes"] = [scene for scene in manifest["scenes"] if scene["id"] in selected]
        if len(manifest["scenes"]) != len(selected):
            parser.error("Unknown scene number")
    geometries = {item["id"]: item for item in json.loads((args.survey/"geometry.json").read_text())}
    configs = {item["camera"]["id"]: item for item in json.loads((args.survey/"camera-import.json").read_text())["cameras"]}
    review = json.loads(args.review.read_text()) if args.review else {}
    rows = []
    for scene in manifest["scenes"]:
        number = scene["id"]
        row = benchmark_row(scene, geometries[number], configs[scene["camera_id"]], review.get(str(number), {}), args)
        rows.append(row)
        metrics = {name: aggregate(rows, name) for name in METRICS}
        write_json(args.output/"benchmark.json", {"metrics": metrics, "scenes": rows,
                   "expected_scenes": len(manifest["scenes"])})
        with (args.output/"benchmark.csv").open("w", newline="", encoding="utf-8") as file:
            csv_report = csv.DictWriter(file, fieldnames=list(rows[0]))
            csv_report.writeheader()
            csv_report.writerows(rows)
        (args.output/"BENCHMARK.md").write_text(render_report(rows, metrics, len(manifest["scenes"])), encoding="utf-8")
        print(number, row["status"], row["measured_people"], row["actual_device"], flush=True)
    if args.compare_to:
        baseline = json.loads(args.compare_to.read_text())
        write_json(args.output/"device-comparison.json", compare_devices(baseline, rows))


if __name__ == "__main__":
    main()
