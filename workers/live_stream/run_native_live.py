"""Resolve public Rutube, supervise the native engine, and publish its annotated HLS."""

import argparse
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path

import cv2
import numpy as np

from citylens_live import payloads
from citylens_live.backend import BackendClient
from citylens_live.hls import HlsConfig, HlsWriter
from citylens_live.rutube import resolve, SourceRefused


class LiveOutput:
    """Keep the same HLS encoder and playlist across source reconnects."""

    def __init__(self, path, fps):
        self.path = path
        self.fps = fps
        self.writer = None

    def submit(self, frame):
        h, w = frame.shape[:2]
        if self.writer is None:
            self.writer = HlsWriter(HlsConfig(self.path, w, h, fps=self.fps, stale_after_s=6))
            self.writer.start()
        cfg = self.writer.cfg
        if (w, h) != (cfg.width, cfg.height):
            frame = cv2.resize(frame, (cfg.width, cfg.height))
        self.writer.submit(frame)

    def stop(self):
        if self.writer is not None:
            self.writer.stop()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--engine', type=Path, required=True)
    parser.add_argument('--model', type=Path, required=True)
    parser.add_argument('--config', type=Path, required=True, help='Existing Rutube worker JSON')
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--backend', action='store_true', help='Register camera and publish native observations')
    parser.add_argument('--window', action='store_true')
    args = parser.parse_args()
    cfg = json.loads(args.config.read_text(encoding='utf-8-sig'))
    scene = json.loads(Path(cfg['scene']).read_text(encoding='utf-8-sig'))
    zones = payloads.zones(cfg['camera']['id'], scene)
    backend = cfg.get('backend', {}) if args.backend else {}
    cfg['backend'] = backend
    if backend.get('url'):
        token = os.environ.get(backend.get('token_env', 'CITYLENS_SERVICE_TOKEN'))
        if not token:
            parser.error('backend enabled but service token is missing')
        client = BackendClient(backend['url'], token)
        target = cfg.get('target_inference_fps', 5)
        camera = payloads.camera(cfg, cfg['worker_id'], target)
        camera['adaptive_fps'] = cfg.get('adaptive_fps', True)
        client.setup(payloads.worker(cfg['worker_id'], 'unknown', None), camera, zones)
        # Native sender uses the same service token name regardless of the JSON alias.
        os.environ['CITYLENS_SERVICE_TOKEN'] = token
    else:
        zones = [{key: value for key, value in zone.items() if key in ('id', 'type', 'points')}
                 for zone in zones]
    delay = 1
    title = 'CityLens LIVE | Native CUDA'
    output = LiveOutput(args.out, cfg.get('output', {}).get('fps', 10))
    try:
        while True:
            try:
                source = resolve(cfg['source']['address'], cfg['source'].get('max_height', 1080))
                stamp = time.monotonic()
                if publish(args, cfg, source, zones, title, output):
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
        output.stop()
        if args.window:
            cv2.destroyAllWindows()


def publish(args, cfg, source, zones, title, output):
    fps = cfg.get('output', {}).get('fps', 10)
    with tempfile.TemporaryDirectory(prefix='citylens-native-') as name:
        directory = Path(name)
        preview = directory / 'latest.jpg'
        config = directory / 'engine.json'
        config.write_text(json.dumps({
            'worker': {'id': cfg['worker_id'], 'backend_url': cfg.get('backend', {}).get('url', '')},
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
        modified = None
        last_frame = time.monotonic()
        try:
            while proc.poll() is None:
                if time.monotonic() - last_frame >= 18:
                    try:
                        proc.terminate()
                        break
                    except PermissionError:
                        # The engine may reconnect internally. Keep reading its preview.
                        last_frame = time.monotonic()
                if preview.exists():
                    version = preview.stat().st_mtime_ns
                    if version != modified:
                        frame = cv2.imdecode(np.fromfile(preview, dtype=np.uint8), cv2.IMREAD_COLOR)
                        if frame is not None:
                            output.submit(frame)
                            if args.window:
                                cv2.imshow(title, frame)
                            modified, last_frame = version, time.monotonic()
                if args.window and cv2.waitKey(1) & 255 == 27:
                    return True
                time.sleep(.025)
        finally:
            if proc.poll() is None:
                try:
                    proc.terminate()
                    try:
                        proc.wait(8)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                finally:
                    # Do not start a second GPU process while this one is alive.
                    proc.wait()
    return False


if __name__ == '__main__':
    main()
