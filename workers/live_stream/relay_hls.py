"""Relay the existing native worker's processed public HLS without starting inference."""

import argparse
import os
import re
import time
from pathlib import Path

import requests

SEGMENT = re.compile(r'[A-Za-z0-9_-]+\.ts')


def relay(api, endpoint, directory, previous, sent):
    path = directory / 'index.m3u8'
    if time.time() - path.stat().st_mtime > 15:
        return previous, sent
    playlist = path.read_bytes()
    if playlist == previous:
        return previous, sent
    files = [line for line in playlist.decode('utf-8').splitlines() if not line.startswith('#') and line]
    if not files or not all(SEGMENT.fullmatch(file) for file in files):
        raise ValueError('Expected local MPEG-TS segment names')
    current = {}
    for file in files:
        with (directory / file).open('rb') as segment:
            stamp = os.fstat(segment.fileno()).st_mtime_ns
            if sent.get(file) != stamp:
                api.put(f'{endpoint}/{file}', data=segment, timeout=8).raise_for_status()
            current[file] = stamp
    api.put(f'{endpoint}/index.m3u8', data=playlist, timeout=8).raise_for_status()
    return playlist, current


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--backend', required=True, help='HTTPS API base ending in /api/v1')
    parser.add_argument('--camera', required=True)
    parser.add_argument('--directory', type=Path, required=True)
    args = parser.parse_args()
    base = args.backend.rstrip('/')
    if not base.startswith('https://') or not base.endswith('/api/v1') or not re.fullmatch(r'[A-Za-z0-9_-]+', args.camera):
        parser.error('expected an HTTPS API base and a valid public camera ID')
    with requests.Session() as api:
        api.headers['Authorization'] = 'Bearer ' + os.environ['CITYLENS_SERVICE_TOKEN']
        previous = None
        sent = {}
        while True:
            try:
                previous, sent = relay(api, f'{base}/live-media/{args.camera}', args.directory, previous, sent)
            except (OSError, ValueError, requests.RequestException) as error:
                print(f'HLS relay: {type(error).__name__}', flush=True)
            time.sleep(1)


if __name__ == '__main__':
    main()
