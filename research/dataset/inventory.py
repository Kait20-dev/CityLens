"""Match the private workbook to numbered media folders without sending data off-host."""

import argparse
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import re
import subprocess

from openpyxl import load_workbook


SCENE_NAME = re.compile(r"Видео\s+(\d+)", re.IGNORECASE)



def only(paths, context):
    paths = sorted(paths)
    if len(paths) != 1:
        raise ValueError(f"{context}: expected one file, found {len(paths)}")
    return paths[0]


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def inventory(root, ffprobe, expected=None):
    files = [p for p in root.rglob("*") if p.is_file()]
    sheet = only((p for p in files if p.suffix.lower() == ".xlsx" and not p.name.startswith("~$")), "Workbook")
    folders = {}
    for folder in (path for path in root.rglob("*") if path.is_dir()):
        match = SCENE_NAME.fullmatch(folder.name.strip())
        if match:
            number = int(match[1])
            if number in folders:
                raise ValueError(f"Duplicate scene folder {number}")
            folders[number] = folder

    workbook = load_workbook(sheet, read_only=True, data_only=True)
    records = []
    try:
        table = workbook.active
        for row in table.iter_rows(min_row=2, max_col=5, values_only=True):
            if all(value is None for value in row):
                continue
            number = int(SCENE_NAME.fullmatch(str(row[0]).strip())[1])
            latitude, longitude = map(float, row[1].split(","))
            width, length, people = row[2:5]
            folder = folders[number]
            video = only((p for p in folder.rglob("*") if p.suffix.lower() == ".mp4"), f"Video {number}")
            picture = only((p for p in folder.rglob("*") if p.suffix.lower() in {".png", ".jpg", ".jpeg"}),
                           f"Annotation {number}")
            probe = json.loads(subprocess.check_output([ffprobe, "-v", "error", "-select_streams", "v:0",
                "-show_streams", "-show_format", "-of", "json", str(video)], text=True))
            stream = probe["streams"][0]
            location = {"latitude": latitude, "longitude": longitude}
            records.append({
                "id": number, "camera_id": f"drivehack-{number:02}",
                "video": str(video.relative_to(root)), "annotation": str(picture.relative_to(root)),
                "location": location, "location_group": f"{latitude:.6f},{longitude:.6f}",
                "sha256": digest(video), "codec": stream["codec_name"], "width_px": stream["width"],
                "height_px": stream["height"], "fps": float(Fraction(stream["avg_frame_rate"])),
                "duration_seconds": float(stream.get("duration") or probe["format"]["duration"]),
                "reference": {"length_m": length, "width_m": width, "people_15min": people,
                              "matches_task_table": ([length, width, people] == expected[str(number)]) if expected else None},
            })
    finally:
        workbook.close()
    records.sort(key=lambda row: row["id"])
    if [r["id"] for r in records] != list(range(1, 11)):
        raise ValueError("Workbook and media must cover scenes 1–10 exactly once")
    groups = sorted({r["location_group"] for r in records},
                    key=lambda group: hashlib.sha256(group.encode()).digest())
    validation = set(groups[:3])
    for row in records:
        row["split"] = "validation" if row["location_group"] in validation else "development"
        row["duplicate_of"] = next((r["id"] for r in records
                                    if r["id"] < row["id"] and r["sha256"] == row["sha256"]), None)
    return {"root": str(root), "workbook": str(sheet.relative_to(root)), "scenes": records}


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--ffprobe", default="ffprobe")
    parser.add_argument("--expected", type=Path, help="Local scene IDs mapped to [length, width, people]")
    args = parser.parse_args()
    expected = json.loads(args.expected.read_text()) if args.expected else None
    write_json(args.output, inventory(args.root.resolve(), args.ffprobe, expected))


if __name__ == "__main__":
    main()
