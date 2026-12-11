"""Run queued uploads with the existing CityLens CUDA executable when the GPU is idle."""

import argparse
import fcntl
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path

import requests


def gpu_idle(gpu: str) -> bool:
    # Reserve the device for the LIVE supervisor, including its reconnect gaps.
    for command in Path('/proc').glob('[0-9]*/cmdline'):
        try:
            if command.stat().st_uid == os.getuid() and any(
                arg.rsplit(b'/', 1)[-1] in (b'run_native_live.py', b'run_live.py')
                for arg in command.read_bytes().split(b'\0')
            ):
                return False
        except (FileNotFoundError, PermissionError, ProcessLookupError):
            continue
    processes = subprocess.check_output(
        ['nvidia-smi', '-i', gpu, '--query-compute-apps=pid', '--format=csv,noheader,nounits'],
        text=True, timeout=5,
    )
    return not processes.strip()


def process(args, root, api, job):
    base = f"{args.backend}/video-worker/{job['id']}/{job['lease']}"
    source = root / 'source.mp4'
    with api.get(base + '/input', stream=True, timeout=30) as response:
        response.raise_for_status()
        with source.open('wb') as content:
            for chunk in response.iter_content(65536):
                content.write(chunk)
    with source.open('rb') as content:
        if content.read(8)[4:] != b'ftyp':
            raise ValueError('Expected MP4 or MOV')
    info = subprocess.check_output(
        ['ffprobe', '-v', 'error', '-protocol_whitelist', 'file', '-select_streams', 'v:0',
         '-show_entries', 'stream=width,height:format=duration', '-of', 'json', str(source)],
        text=True, timeout=20,
    )
    info = json.loads(info)
    video = info['streams'][0]
    duration = float(info['format']['duration'])
    if not (0 < duration <= 600 and 0 < video['width'] <= 3840 and 0 < video['height'] <= 2160):
        raise ValueError('Unsupported video duration or dimensions')
    if not gpu_idle(args.gpu):
        return {'status': 'queued'}

    def zone(name, kind, points):
        return {'id': name, 'type': kind, 'points': [{'x': x, 'y': y} for x, y in points]}

    config = root / 'engine.json'
    annotated = root / 'annotated.mp4'
    trace = root / 'observations.jsonl'
    config.write_text(json.dumps({
        'worker': {'id': 'upload-worker'},
        'detector': {'model': str(args.model.resolve()), 'adapter': 'advanced', 'device': 'cuda',
                     'input_width': 640, 'input_height': 640, 'confidence': .12},
        'cameras': [{'id': job['id'], 'source': {'type': 'file', 'uri': str(source)},
                     'zones': [zone('frame', 'polygon', [(0, 0), (1, 0), (1, 1), (0, 1)]),
                               zone('center', 'line', [(0, .5), (1, .5)])],
                     'tracker': 'bytetrack_dt', 'target_fps': 10, 'adaptive': False,
                     'analyze_visibility': True, 'debug_output': str(annotated), 'trace_output': str(trace)}],
    }), encoding='utf-8')
    engine_env = os.environ.copy()
    engine_env.pop('CITYLENS_BACKEND_URL', None)
    engine_env['CUDA_VISIBLE_DEVICES'] = args.gpu
    observations = subprocess.check_output(
        [str(args.engine.resolve()), str(config)], text=True, timeout=900, env=engine_env,
    )
    summary = json.loads(observations.strip().splitlines()[-1])
    if 'cuda' not in summary['provider'].lower():
        raise ValueError('GPU processing required')
    result = summarize(summary, trace)
    final = root / 'processed.mp4'
    subprocess.run(
        ['ffmpeg', '-v', 'error', '-i', str(annotated), '-an', '-c:v', 'libx264', '-threads', '2',
         '-preset', 'fast', '-crf', '22', '-pix_fmt', 'yuv420p', '-movflags', '+faststart', str(final)],
        check=True, timeout=180,
    )
    with final.open('rb') as content:
        response = api.put(base + '/output', data=content, timeout=30)
        response.raise_for_status()
    return {'status': 'completed', 'result': result}


def summarize(summary, trace):
    observed = summary['observed_seconds_by_zone'].get('frame', 0)
    crossings = summary['person_forward_crossings'] + summary['person_backward_crossings']
    visibility_total = 0.0
    samples = 0
    with trace.open(encoding='utf-8') as stream:
        for line in stream:
            coverage = json.loads(line)['visibility'].get('coverage')
            if coverage is not None:
                visibility_total += coverage
                samples += 1
    return {
        'people_in_zone': summary['max_people_in_zone'],
        'line_crossings': crossings if observed > 0 else None,
        'flow_per_min': crossings * 60 / observed if observed > 0 else None,
        'visibility_percent': 100 * visibility_total / samples if samples else None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--backend', required=True, help='HTTPS API base ending in /api/v1')
    parser.add_argument('--engine', type=Path, required=True)
    parser.add_argument('--model', type=Path, required=True)
    parser.add_argument('--lock', type=Path, required=True, help='Shared lock path on the GPU host')
    parser.add_argument('--gpu', default='0')
    args = parser.parse_args()
    args.backend = args.backend.rstrip('/')
    if not args.backend.startswith('https://') or not args.backend.endswith('/api/v1'):
        parser.error('backend must use HTTPS and end in /api/v1')
    for file in (args.engine, args.model):
        if not file.is_file():
            parser.error(f'missing file: {file}')
    with requests.Session() as api, args.lock.open('a') as lock:
        api.headers['Authorization'] = 'Bearer ' + os.environ['CITYLENS_SERVICE_TOKEN']
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        pending = None
        while True:
            try:
                if pending:
                    base, result = pending
                    response = api.post(base + '/finish', json=result, timeout=8)
                    if response.status_code != 409:
                        response.raise_for_status()
                    pending = None
                if gpu_idle(args.gpu):
                    response = api.post(args.backend + '/video-worker/claim', timeout=8)
                    response.raise_for_status()
                    if response.status_code != 204:
                        job = response.json()
                        base = f"{args.backend}/video-worker/{job['id']}/{job['lease']}"
                        with tempfile.TemporaryDirectory(prefix='citylens-upload-') as name:
                            try:
                                result = process(args, Path(name), api, job)
                            except requests.RequestException:
                                raise  # The expired lease makes interrupted transfers retryable.
                            except (OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError) as error:
                                print(f"Video {job['id']} failed: {type(error).__name__}", flush=True)
                                result = {'status': 'failed'}
                            pending = (base, result)
                        continue
            except (OSError, requests.RequestException, subprocess.SubprocessError) as error:
                print(f'Upload worker unavailable: {type(error).__name__}', flush=True)
            time.sleep(5)


if __name__ == '__main__':
    main()
