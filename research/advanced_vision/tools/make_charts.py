#!/usr/bin/env python3
"""Comparison charts from benchmark CSV/JSONL (no numbers are typed by hand).

  make_charts.py --detect-jsonl results/shibuya_*.jsonl --counts-csv results/counts.csv --out docs/advanced_vision/
"""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

INK, MUTED, GRID = "#1f2328", "#6e7781", "#d0d7de"
C_BASE, C_LIVE, C_EXT, C_OTHER = "#8c959f", "#0969da", "#bf3989", "#57606a"


def style(ax, title, xlabel, ylabel):
    ax.set_title(title, loc="left", fontsize=12, color=INK, pad=10)
    ax.set_xlabel(xlabel, color=MUTED)
    ax.set_ylabel(ylabel, color=MUTED)
    ax.grid(True, color=GRID, linewidth=0.6)
    ax.set_axisbelow(True)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("left", "bottom"):
        ax.spines[s].set_color(GRID)
    ax.tick_params(colors=MUTED)


def detect_chart(rows: list[dict], highlight: dict, out: Path, title: str) -> None:
    fig, ax = plt.subplots(figsize=(8.5, 5.2), dpi=150)
    for k, r in enumerate(rows):
        # tune: best threshold of the sweep (that is how thresholds were chosen);
        # test: the frozen threshold only, never the best one found on test
        best = r["best_f1"] if r.get("split") == "tune" and r.get("best_f1") else {"f1": r["f1"]}
        name = r["experiment"]
        color = highlight.get(name, C_OTHER)
        ax.scatter(r["detect_mean_ms"] / 1000, best["f1"], s=46 if color != C_OTHER else 26, color=color, zorder=3)
        ax.annotate(name, (r["detect_mean_ms"] / 1000, best["f1"]), xytext=(5, 3 if k % 2 == 0 else -11), textcoords="offset points", fontsize=7.5, color=color if color != C_OTHER else MUTED)
    ax.set_xscale("log")
    style(ax, title, "detect time per 1080p frame, s (CPU, 2 cores, log scale)", "F1, person (tune: best threshold; test: frozen threshold)")
    ax.set_ylim(0, 1)
    fig.tight_layout()
    fig.savefig(out)
    plt.close(fig)


def counts_chart(rows: list[dict], series: list[tuple[str, str, str, str]], out: Path, split: str) -> None:
    videos = sorted({r["video"] for r in rows if r["split"] == split}, key=lambda v: int(v.replace("video", "")))
    gt = {r["video"]: int(r["gt"]) for r in rows}
    fig, ax = plt.subplots(figsize=(8.5, 4.8), dpi=150)
    n = len(series) + 1
    w = 0.8 / n
    xs = range(len(videos))
    ax.bar([x - 0.4 + w / 2 for x in xs], [gt[v] for v in videos], width=w, color="#d0d7de", label="ручной счёт организаторов")
    for k, (det, trk, label, color) in enumerate(series, start=1):
        vals = []
        for v in videos:
            m = [r for r in rows if r["video"] == v and r["detector"] == det and r["tracker"] == trk and r["metric"] == "gate" and int(r["decimate"]) == 1]
            vals.append(int(m[0]["pred"]) if m else 0)
        ax.bar([x - 0.4 + w / 2 + k * w for x in xs], vals, width=w, color=color, label=label)
    ax.set_xticks(list(xs), [v.replace("video", "Видео ") for v in videos])
    style(ax, f"Пешеходы за 15 минут, выборка {split}", "", "человек / 15 мин")
    ax.legend(frameon=False, fontsize=8, loc="upper left")
    fig.tight_layout()
    fig.savefig(out)
    plt.close(fig)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--detect-jsonl", nargs="*", default=[])
    ap.add_argument("--counts-csv")
    ap.add_argument("--series", default="[]", help='JSON list of [detector, tracker, label, color]')
    ap.add_argument("--highlight", default="{}", help='JSON {experiment: colour}')
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    highlight = json.loads(args.highlight)
    for path in args.detect_jsonl:
        rows = [json.loads(l) for l in Path(path).read_text().splitlines() if l.strip()]
        split = rows[0].get("split", "")
        detect_chart(rows, highlight, out / f"detect_{Path(path).stem}.png", f"Shibuya, ночь и дождь: точность против времени ({split})")
    if args.counts_csv:
        rows = list(csv.DictReader(open(args.counts_csv)))
        series = [tuple(s) for s in json.loads(args.series)]
        for split in ("tune", "test"):
            counts_chart(rows, series, out / f"counts_{split}.png", split)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
