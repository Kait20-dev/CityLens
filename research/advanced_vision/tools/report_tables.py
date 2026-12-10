#!/usr/bin/env python3
"""Markdown tables for docs/ADVANCED_VISION.md, generated from result files (no hand-typed numbers).

  report_tables.py detect --tune T.jsonl --test S.jsonl
  report_tables.py counts --csv counts.csv
  report_tables.py latency --json latency.json
"""

from __future__ import annotations

import argparse
import csv
import json
from collections import defaultdict
from pathlib import Path

import numpy as np


def detect(args) -> None:
    tune = {}
    for f in args.tune:
        tune.update({json.loads(l)["experiment"]: json.loads(l) for l in Path(f).read_text().splitlines() if l.strip()})
    frozen = {e["name"]: e["conf"] for e in json.loads(Path(args.exp_file).read_text())}
    test = {json.loads(l)["experiment"]: json.loads(l) for l in Path(args.test).read_text().splitlines() if l.strip()}
    print("| Конфигурация | Окон на кадр | Порог (с tune) | Tune F1 | Test P | Test R | Test F1 | Test ошибка числа людей на фрагмент |")
    print("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for name, r in test.items():
        t = tune.get(name)
        tf1 = f"{t['best_f1']['f1']:.3f}" if t and t.get("best_f1") else "—"
        conf = frozen.get(name)
        print(f"| `{name}` | {r['windows']} | {conf if conf is not None else '—'} | {tf1} | {r['precision']:.3f} | {r['recall']:.3f} | **{r['f1']:.3f}** | {r['count_mae']:.1f} |")


def counts(args) -> None:
    rows = list(csv.DictReader(open(args.csv)))
    agg = defaultdict(list)
    for r in rows:
        agg[(r["detector"], r["tracker"], int(r["decimate"]), r["metric"], r["split"])].append(r)
    print("| Детектор | Трекер | Частота инференса, кадр/с | Метрика | Выборка | MAE, чел/15 мин | MAPE | Сумма: модель / ручной счёт |")
    print("| --- | --- | ---: | --- | --- | ---: | ---: | ---: |")
    for k in sorted(agg, key=lambda k: (k[4] != "tune", k[0], k[1], k[2], k[3])):
        rs = agg[k]
        if args.only_metric and k[3] != args.only_metric:
            continue
        mae = np.mean([int(r["abs_err"]) for r in rs])
        mape = np.mean([float(r["rel_err"]) for r in rs])
        fps = np.mean([float(r["eff_fps"]) for r in rs])
        print(f"| `{k[0]}` | `{k[1]}` | {fps:.2f} | {k[3]} | {k[4]} ({len(rs)}) | {mae:.1f} | {mape:.0%} | {sum(int(r['pred']) for r in rs)} / {sum(int(r['gt']) for r in rs)} |")


def per_video(args) -> None:
    rows = [r for r in csv.DictReader(open(args.csv)) if r["metric"] == args.metric and int(r["decimate"]) == 1]
    series = [s.split(":", 2) for s in args.series]
    videos = sorted({r["video"] for r in rows}, key=lambda v: int(v.replace("video", "")))
    head = " | ".join(lbl for _, _, lbl in series)
    print(f"| Видео | Выборка | Ручной счёт | {head} |")
    print("| --- | --- | ---: | " + " | ".join("---:" for _ in series) + " |")
    for v in videos:
        vr = [r for r in rows if r["video"] == v]
        cells = []
        for det, trk, _ in series:
            m = [r for r in vr if r["detector"] == det and r["tracker"] == trk]
            cells.append(m[0]["pred"] if m else "—")
        print(f"| {v.replace('video', 'Видео ')} | {vr[0]['split']} | {vr[0]['gt']} | " + " | ".join(cells) + " |")


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("detect")
    d.add_argument("--tune", nargs="+", required=True)
    d.add_argument("--exp-file", required=True, help="experiments file of the test run (frozen thresholds)")
    d.add_argument("--test", required=True)
    c = sub.add_parser("counts")
    c.add_argument("--csv", required=True)
    c.add_argument("--only-metric")
    p = sub.add_parser("per-video")
    p.add_argument("--csv", required=True)
    p.add_argument("--metric", default="gate")
    p.add_argument("--series", nargs="+", required=True, help="detector:tracker:label")
    args = ap.parse_args()
    {"detect": detect, "counts": counts, "per-video": per_video}[args.cmd](args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
