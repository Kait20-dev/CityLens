#!/usr/bin/env python3
"""Копирует неизменённые документы Rust CLI в автономный frontend."""
import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
import re
import shutil

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('export_dir', type=Path)
parser.add_argument('--source-commit', required=True)
args = parser.parse_args()
if not re.fullmatch(r'[0-9a-f]{40}', args.source_commit):
    parser.error('--source-commit должен быть полным SHA исходного Rust-коммита')
source = args.export_dir.resolve()
index = json.loads((source / 'index.json').read_text())
if index.get('metadata', {}).get('format') != 'citylens-coverage/1':
    parser.error('Ожидался экспорт citylens-coverage/1')
paths = ['cameras.json', 'infrastructure.geojson', 'camera_geometry.geojson']
for scenario in index['scenarios']:
    path = scenario['file']
    if not re.fullmatch(r'scenarios/[a-zA-Z0-9_-]+\.json', path):
        parser.error('Недопустимый путь сценария: ' + path)
    paths.append(path)
# Validate the complete source before replacing files. No geometry conversion.
checksums = {path: hashlib.sha256((source / path).read_bytes()).hexdigest()
             for path in [*paths, 'index.json']}
destination = Path(__file__).resolve().parents[1] / 'public' / 'coverage' / 'engine'
for path in [*paths, 'index.json']:
    target = destination / path
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + '.tmp')
    shutil.copyfile(source / path, temporary)
    temporary.replace(target)
manifest = {
    'source_repository': 'Kait20-dev/CityLens',
    'source_branch': 'feat/coverage-engine',
    'source_commit': args.source_commit,
    'command': 'citylens-coverage export DIR',
    'exported_at': datetime.now(timezone.utc).isoformat(),
    'format': index['metadata']['format'],
    'seed': index['metadata'].get('seed'),
    'synthetic': index['metadata']['synthetic'],
    'sha256': checksums,
}
(destination / 'provenance.json').write_text(json.dumps(manifest, indent=2) + '\n')
print(f'Скопировано {len(checksums)} документов без изменения содержимого в {destination}')
