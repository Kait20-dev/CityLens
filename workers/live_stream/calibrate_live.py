"""Fit the existing calibration model to a snapshot of a live observation window."""

import argparse
import json
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'research/calibration'))
from citylens_calib.cli import read_frames, load_regions, run_calibration, Settings
from citylens_calib.observations import load_tracks_jsonl
from citylens_calib.viz import birdseye, save


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('snapshot', type=Path)
    args = parser.parse_args()
    directory = args.snapshot
    settings = json.loads((directory / 'input.json').read_text(encoding='utf-8'))
    width, height = settings['size']
    manual = np.zeros((height, width), np.uint8)
    polygon = np.rint(np.asarray(settings['polygon']) * [width - 1, height - 1]).astype(np.int32)
    cv2.fillPoly(manual, [polygon], 1)
    with np.load(settings['mapillary']) as data:
        automatic = cv2.resize(data['pedestrian_candidate'], (width, height),
                               interpolation=cv2.INTER_NEAREST) > 0
    useful = (manual > 0) & automatic
    union = (manual > 0) | automatic
    comparison = {'manual_pixels': int(manual.sum()), 'automatic_pixels': int(automatic.sum()),
                  'intersection_pixels': int(useful.sum()), 'iou': float(useful.sum() / union.sum()),
                  'manual_coverage': float(useful.sum() / manual.sum())}
    (directory / 'zone-comparison.json').write_text(json.dumps(comparison), encoding='utf-8')
    if not useful.any():
        return {'status': 'unavailable', 'reason': 'manual zone and Mapillary do not overlap'}
    mask = directory / 'useful.png'
    ok, encoded = cv2.imencode('.png', useful.astype(np.uint8) * 255)
    if not ok:
        raise RuntimeError('Cannot encode calibration mask')
    mask.write_bytes(encoded.tobytes())
    output = directory / 'fit'
    frames = read_frames(directory / 'frames')
    regions, outline = load_regions(argparse.Namespace(region_mask=mask, polygon=None), (width,height))
    boxes = load_tracks_jsonl(directory / 'tracks.jsonl', (width,height))
    report = run_calibration(frames, boxes, regions, outline, None, output,
                             camera_id=settings['camera'], zone_id=settings['zone'],
                             space_type='sidewalk', settings=Settings(bootstrap=10))
    result = json.loads((output / 'calibration.json').read_text(encoding='utf-8'))
    conflicts = [note for note in result.get('notes', []) if
                 note.startswith(('outvoted_', 'disagrees_with_')) or note == 'vehicle_scale_inconsistent']
    if conflicts:
        result.update(status='unconfirmed', reason=', '.join(conflicts))
    if result['status'] == 'valid' and result.get('contract_validation') == 'ok':
        save(output / 'birdseye-grid.jpg', birdseye(frames[0], report['_camera'], regions, grid_m=1))
    elif result['status'] == 'valid':
        result.update(status='unconfirmed', reason='geometry validation failed')
    return result


if __name__ == '__main__':
    try:
        result = main()
    except Exception as error:
        result = {'status': 'unavailable', 'reason': str(error)}
    status = Path(sys.argv[1]) / 'status.json'
    temporary = status.with_suffix('.tmp')
    temporary.write_text(json.dumps(result), encoding='utf-8')
    temporary.replace(status)
