"""Render a cropped offline clip with the native CUDA engine."""
import argparse
import json
import shutil
import subprocess
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('engine', 'model', 'video', 'mask', 'out'):
        parser.add_argument('--' + arg, required=True, type=Path)
    parser.add_argument('--start', required=True, type=float)
    parser.add_argument('--duration', required=True, type=float)
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    clip = out / 'source.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-ss', str(args.start), '-i', str(args.video),
                    '-t', str(args.duration), '-an', '-vf', 'crop=3120:1756:0:162',
                    '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '16', str(clip)], check=True)
    shutil.copyfile(args.mask, out / 'mapillary-ground.npz')
    intermediate = out / 'native-overlay.mp4'
    points = [{'x': x, 'y': y} for x, y in ((0,0), (1,0), (1,1), (0,1))]
    config = out / 'engine.json'
    config.write_text(json.dumps({
        'worker': {'id': 'native-extreme'},
        'detector': {'model': str(args.model.resolve()), 'adapter': 'advanced', 'device': 'cuda',
                     'input_width': 640, 'input_height': 640, 'tile_size': 640, 'tile_overlap': .35,
                     'confidence': .08, 'nms_iou': .5},
        'cameras': [{'id': out.name, 'source': {'type': 'file', 'uri': str(clip)},
                     'tracker': 'bytetrack_dt', 'target_fps': 120, 'adaptive': False,
                     'new_track_confidence': .18, 'lost_seconds': 3,
                     'inference_view': 'tile', 'analyze_visibility': True,
                     'zones': [{'id': 'frame', 'type': 'polygon', 'points': points}],
                     'debug_output': str(intermediate), 'trace_output': str(out / 'observations.jsonl')}],
    }), encoding='utf-8')
    subprocess.run([str(args.engine.resolve()), str(config)], check=True)
    final = out / 'processed.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-i', str(intermediate), '-c:v', 'libx264',
                    '-preset', 'fast', '-crf', '19', '-pix_fmt', 'yuv420p',
                    '-movflags', '+faststart', str(final)], check=True)
    subprocess.run(['ffmpeg', '-v', 'error', '-xerror', '-i', str(final), '-f', 'null', '-'], check=True)


if __name__ == '__main__':
    main()
