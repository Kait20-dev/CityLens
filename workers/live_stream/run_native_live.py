"""Resolve public Rutube, supervise the native engine, and publish its annotated HLS."""

import argparse
import json
import subprocess
import tempfile
import time
from pathlib import Path

import cv2
import numpy as np

from citylens_live.hls import HlsConfig, HlsWriter
from citylens_live.rutube import resolve, SourceRefused


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--engine', type=Path, required=True)
    parser.add_argument('--model', type=Path, required=True)
    parser.add_argument('--config', type=Path, required=True, help='Existing Rutube worker JSON')
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--window', action='store_true')
    args = parser.parse_args()
    cfg = json.loads(args.config.read_text(encoding='utf-8-sig'))
    scene = json.loads(Path(cfg['scene']).read_text(encoding='utf-8-sig'))
    zones = [{'id': zone['id'], 'type': kind, 'points': [
        {'x': x, 'y': y} for x, y in points]}
        for kind, entries in [('polygon', scene['zones']), ('line', scene['lines'])]
        for zone in entries
        for points in [zone['polygon'] if kind == 'polygon' else [zone['a'], zone['b']]]]
    delay = 1
    title = 'CityLens LIVE | Native CUDA'
    try:
        while True:
            try:
                source = resolve(cfg['source']['address'], cfg['source'].get('max_height', 1080))
                stamp = time.monotonic()
                if publish(args, cfg, source, zones, title):
                    return
                if time.monotonic() - stamp > 30:
                    delay = 1
            except SourceRefused:
                raise
            except OSError as error:
                print(f'Native LIVE restart: {type(error).__name__}', flush=True)
            time.sleep(delay)
            delay = min(30, 2 * delay)
    except KeyboardInterrupt:
        pass
    finally:
        if args.window:
            cv2.destroyAllWindows()


def publish(args, cfg, source, zones, title):
    fps = cfg.get('output', {}).get('fps', 10)
    with tempfile.TemporaryDirectory(prefix='citylens-native-') as name:
        directory = Path(name)
        preview = directory / 'latest.jpg'
        config = directory / 'engine.json'
        config.write_text(json.dumps({
            'worker': {'id': cfg['worker_id']},
            'detector': {'model': str(args.model.resolve()), 'adapter': 'advanced',
                         'device': 'cuda', 'input_width': 640, 'input_height': 640,
                         'confidence': .12},
            'cameras': [{'id': cfg['camera']['id'], 'source': {'type': 'http', 'uri': source.media_url},
                         'zones': zones, 'tracker': 'bytetrack_dt', 'analyze_visibility': True,
                         'target_fps': cfg.get('target_inference_fps', fps), 'inference_view': 'tile',
                         'preview_output': str(preview)}],
        }), encoding='utf-8')
        # FFmpeg diagnostics can contain signed source URLs.
        proc = subprocess.Popen([str(args.engine.resolve()), str(config)], stderr=subprocess.DEVNULL)
        writer = None
        modified = None
        last_frame = time.monotonic()
        try:
            while proc.poll() is None and time.monotonic() - last_frame < 18:
                if preview.exists():
                    version = preview.stat().st_mtime_ns
                    if version != modified:
                        frame = cv2.imdecode(np.fromfile(preview, dtype=np.uint8), cv2.IMREAD_COLOR)
                        if frame is not None:
                            if writer is None:
                                h, w = frame.shape[:2]
                                writer = HlsWriter(HlsConfig(args.out, w, h, fps=fps))
                                writer.start()
                            writer.submit(frame)
                            if args.window:
                                cv2.imshow(title, frame)
                            modified, last_frame = version, time.monotonic()
                if args.window and cv2.waitKey(1) & 255 == 27:
                    return True
                time.sleep(.025)
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(8)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            if writer:
                writer.stop()
    return False


if __name__ == '__main__':
    main()
