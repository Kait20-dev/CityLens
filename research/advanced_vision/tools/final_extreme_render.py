"""Offline CUDA analysis and replayable CityLens presentation renders for two clips."""
import json
import pickle
import subprocess
import sys
import time
from collections import deque
from pathlib import Path

import cv2 as cv
import imageio_ffmpeg
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from citylens_vision.pipeline import FrameProcessor, load_scene
from citylens_vision.debug_layers import VisibilityDebug
from citylens_vision.render import COLORS
from citylens_vision.types import CLASS_NAMES

ROOT = Path('dataset.local/final-renders')
PROFILE = Path('research/advanced_vision/configs/recovery_cuda.json')
CROP = (0, 162, 3120, 1756)
CLIPS = (
    ('akihabara', 'dataset.local/Screencast From 2026-12-10 17-12-20.mp4', 12., 50.),
    ('shibuya', 'dataset.local/Screencast From 2026-12-10 17-29-40.mp4', 35., 60.),
)
ANALYSIS_FPS = 10.
SIZE = (1920, 1080)


def log(*parts):
    print(*parts, flush=True)


def atomic_json(path, value):
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(path)


def static_layers(name, video, begin, out):
    path = out / 'mapillary-ground.npz'
    if not path.exists():
        times = ','.join(str(begin + offset) for offset in (0, 4, 8))
        command = [sys.executable, 'research/advanced_vision/tools/cache_mapillary.py', video,
                   '--output', str(path), '--crop', ','.join(map(str, CROP)), '--samples', times]
        log(name, 'Mapillary static vote', times)
        subprocess.run(command, check=True)
    with np.load(path) as cache:
        layers = {key: cache[key] for key in cache.files}
    return layers


def source_info(video):
    cap = cv.VideoCapture(video)
    if not cap.isOpened():
        raise RuntimeError(f'Cannot open {video}')
    fps = float(cap.get(cv.CAP_PROP_FPS))
    frames = int(cap.get(cv.CAP_PROP_FRAME_COUNT))
    width, height = int(cap.get(3)), int(cap.get(4))
    cap.release()
    if not 20 <= fps <= 60 or width < 3120 or height < 1918:
        raise ValueError(f'Unexpected source properties: {video}: {width}x{height} {fps} fps')
    return fps, frames


def analyze(name, video, begin, end, out, profile, layers, fps, total_frames):
    data = out / 'observations.jsonl'
    state_path = out / 'analysis-checkpoint.pkl'
    start_index = round(begin * fps)
    stop_index = min(round(end * fps), total_frames)
    processor = FrameProcessor(profile, 'dataset.local/models', CROP[2], CROP[3],
                               load_scene(None, CROP[2], CROP[3]), threads=2)
    visibility = VisibilityDebug()
    next_index = start_index
    sample = 0
    if state_path.exists() and data.exists():
        state = pickle.loads(state_path.read_bytes())  # own local checkpoint only
        if state['video'] != video or state['start'] != begin or state['end'] != end:
            raise ValueError('Checkpoint belongs to different input')
        next_index, sample = state['next_index'], state['sample']
        processor.tracker = state['tracker']
        visibility = state['visibility']
        # Trim any lines written after the last durable checkpoint.
        with data.open(encoding='utf-8') as handle:
            rows = [next(handle) for _ in range(sample)]
        data.write_text(''.join(rows), encoding='utf-8')
        log(name, 'resuming analysis', sample, 'samples')
    cap = cv.VideoCapture(video)
    cap.set(cv.CAP_PROP_POS_FRAMES, next_index)
    frame_index = next_index
    next_t = begin + sample / ANALYSIS_FPS
    last_checkpoint = time.monotonic()
    try:
        with data.open('a', encoding='utf-8') as journal:
            while frame_index < stop_index:
                ok, source = cap.read()
                if not ok:
                    raise RuntimeError(f'Source decode failed at frame {frame_index}')
                t = frame_index / fps
                if t + .5 / fps < next_t:
                    frame_index += 1
                    continue
                x, y, w, h = CROP
                frame = source[y:y+h, x:x+w]
                dets, tracks, _ = processor.step(frame, t)
                bad_mask, issues = visibility.assess(frame, t)
                observation = {
                    'source_frame': frame_index, 'source_time_s': t,
                    'detections': {'boxes': dets.boxes.tolist(), 'scores': dets.scores.tolist(),
                                   'classes': dets.classes.tolist()},
                    'tracks': [{'id': tr.tid, 'class': CLASS_NAMES[tr.cls],
                                'score': float(tr.score), 'box': [float(v) for v in tr.box]}
                               for tr in tracks],
                    'image_issues': issues,
                    'quality_cells': (cv.resize(bad_mask, (12, 8), interpolation=cv.INTER_AREA) > 127).astype(np.uint8).tolist(),
                }
                journal.write(json.dumps(observation, ensure_ascii=False) + '\n')
                sample += 1
                next_t = begin + sample / ANALYSIS_FPS
                frame_index += 1
                if time.monotonic() - last_checkpoint >= 30 or frame_index >= stop_index:
                    journal.flush()
                    state = {'video': video, 'start': begin, 'end': end, 'next_index': frame_index,
                             'sample': sample, 'tracker': processor.tracker, 'visibility': visibility}
                    tmp = state_path.with_suffix('.tmp')
                    tmp.write_bytes(pickle.dumps(state, protocol=5))
                    tmp.replace(state_path)
                    atomic_json(out / 'progress.json', {'stage': 'analysis', 'samples': sample,
                                                        'source_time_s': t, 'end_s': end})
                    log(name, f'analysis {t:.1f}/{end:.1f}s, samples={sample}')
                    last_checkpoint = time.monotonic()
    finally:
        cap.release()
    atomic_json(out / 'progress.json', {'stage': 'render', 'samples': sample,
                                        'source_time_s': end, 'end_s': end})
    return data


def draw(source, observation, layers, trails, name, sampled):
    x, y, w, h = CROP
    image = cv.resize(source[y:y+h, x:x+w], SIZE, interpolation=cv.INTER_AREA)
    width, height = SIZE
    sx, sy = width / w, height / h
    for key, color, opacity in (('road', (165, 95, 35), .12),
                                ('sidewalk', (65, 190, 95), .20),
                                ('crosswalk_candidates', (215, 210, 65), .23),
                                ('obstacles', (155, 80, 155), .23)):
        mask = cv.resize(layers[key], SIZE, interpolation=cv.INTER_NEAREST) > 0
        image[mask] = (image[mask] * (1-opacity) + np.array(color) * opacity).astype(np.uint8)
    pedestrian = cv.resize(layers['pedestrian_candidate'], SIZE, interpolation=cv.INTER_NEAREST)
    contours, _ = cv.findContours(pedestrian, cv.RETR_LIST, cv.CHAIN_APPROX_SIMPLE)
    cv.drawContours(image, contours, -1, (100, 230, 150), 1, cv.LINE_AA)
    bad = np.array(observation['quality_cells'], np.uint8)
    bad = cv.resize(bad, SIZE, interpolation=cv.INTER_NEAREST) > 0
    image[bad] = (image[bad] * .68 + np.array([35, 45, 215]) * .32).astype(np.uint8)
    t = observation['source_time_s']
    for tr in observation['tracks']:
        box = tr['box']
        px, py = (box[0]+box[2]) * .5 * sx, box[3] * sy
        history = trails.setdefault(tr['id'], deque())
        if sampled:
            if history and (t-history[-1][0] > .35 or
                            np.hypot(px-history[-1][1], py-history[-1][2]) > max(10, (box[3]-box[1])*sy*.6)):
                history.clear()
            history.append((t, px, py))
            while history and t-history[0][0] > 2.5:
                history.popleft()
        if len(history) > 1:
            points = np.array([(round(a), round(b)) for _, a, b in history], np.int32)
            cv.polylines(image, [points], False, (50, 225, 235), 2, cv.LINE_AA)
        a, b, c, d = round(box[0]*sx), round(box[1]*sy), round(box[2]*sx), round(box[3]*sy)
        color = COLORS[tr['class']]
        cv.rectangle(image, (a,b), (c,d), color, 2, cv.LINE_AA)
        cv.circle(image, (round(px), round(py)), 4, color, -1, cv.LINE_AA)
        label = f"{tr['class'].upper()}  {tr['id']}"
        cv.putText(image, label, (a+2, max(22,b-7)), cv.FONT_HERSHEY_SIMPLEX,
                   .48, (10,15,20), 3, cv.LINE_AA)
        cv.putText(image, label, (a+2, max(22,b-7)), cv.FONT_HERSHEY_SIMPLEX,
                   .48, color, 1, cv.LINE_AA)
    for track_id in list(trails):
        if trails[track_id] and t-trails[track_id][-1][0] > 2.5:
            del trails[track_id]
    people = sum(tr['class']=='person' for tr in observation['tracks'])
    vehicles = sum(tr['class']!='person' for tr in observation['tracks'])
    panel = image[:96].copy()
    panel[:] = (20, 26, 32)
    image[:96] = cv.addWeighted(image[:96], .13, panel, .87, 0)
    cv.putText(image, f'CITYLENS   /   {name.upper()}   /   YOLOX-X CUDA + ByteTrackDt',
               (24, 35), cv.FONT_HERSHEY_SIMPLEX, .8, (245,245,245), 2, cv.LINE_AA)
    cv.putText(image, f"{t:06.2f}s  |  PEOPLE {people}  VEHICLES {vehicles}  |  MAPILLARY  |  IMAGE: {', '.join(observation['image_issues']) or 'OK'}",
               (24, 73), cv.FONT_HERSHEY_SIMPLEX, .63, (215,225,230), 1, cv.LINE_AA)
    cv.putText(image, '10 Hz observations | original playback FPS | image quality is not detection accuracy | metric scale unavailable',
               (22, height-18), cv.FONT_HERSHEY_SIMPLEX, .49, (250,250,250), 2, cv.LINE_AA)
    return image


def contact_sheet(out, thumbnails):
    if not thumbnails:
        return
    width, height = 640, 360
    sheet = np.zeros((height*2, width*3, 3), np.uint8)
    for index, frame in enumerate(thumbnails[:6]):
        sheet[(index//3)*height:(index//3+1)*height,
              (index%3)*width:(index%3+1)*width] = cv.resize(frame, (width,height))
    cv.imwrite(str(out / 'contact-sheet.jpg'), sheet)


def render(name, video, begin, end, out, layers, fps, total_frames):
    observations = [json.loads(line) for line in (out/'observations.jsonl').read_text(encoding='utf-8').splitlines()]
    if not observations:
        raise RuntimeError('No observations available')
    cap = cv.VideoCapture(video)
    start, stop = round(begin*fps), min(round(end*fps), total_frames)
    cap.set(cv.CAP_PROP_POS_FRAMES, start)
    temporary = out / 'rendering.mp4'
    writer = imageio_ffmpeg.write_frames(str(temporary), SIZE, fps=fps, codec='libx264',
        pix_fmt_in='bgr24', pix_fmt_out='yuv420p',
        output_params=['-preset','medium','-crf','18','-movflags','+faststart'], macro_block_size=2)
    writer.send(None)
    trails = {}
    thumbnails = []
    positions = {round((start + (stop-start)*fraction/5)): fraction for fraction in range(6)}
    observation_index = 0
    try:
        for frame_index in range(start, stop):
            ok, source = cap.read()
            if not ok: raise RuntimeError(f'Decode failed at {frame_index}')
            advanced = False
            while observation_index+1 < len(observations) and observations[observation_index+1]['source_frame'] <= frame_index:
                observation_index += 1
                advanced = True
            if frame_index == start: advanced = True
            image = draw(source, observations[observation_index], layers, trails, name, advanced)
            writer.send(image)
            if frame_index in positions:
                thumbnails.append(image)
            if (frame_index-start) % 150 == 0:
                log(name, f'rendered {frame_index-start}/{stop-start} frames')
        writer.close()
        writer = None
        temporary.replace(out / f'{name}.mp4')
        contact_sheet(out, thumbnails)
        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        subprocess.run([ffmpeg, '-v', 'error', '-xerror', '-i', str(out/f'{name}.mp4'),
                        '-f', 'null', '-'], check=True, stdout=subprocess.DEVNULL)
        atomic_json(out/'progress.json', {'stage':'complete', 'frames':stop-start,
                                          'source_fps':fps, 'samples':len(observations),
                                          'mp4_full_decode':'passed'})
    finally:
        if writer: writer.close()
        cap.release()


def main():
    ROOT.mkdir(parents=True, exist_ok=True)
    profile = json.loads(PROFILE.read_text(encoding='utf-8'))
    for name, video, begin, end in CLIPS:
        out = ROOT/name
        out.mkdir(parents=True, exist_ok=True)
        if (out/'progress.json').exists() and json.loads((out/'progress.json').read_text())['stage']=='complete':
            log(name, 'already complete')
            continue
        fps, total_frames = source_info(video)
        atomic_json(out/'settings.json', {'video':video,'interval_s':[begin,end], 'crop_xywh':CROP,
                    'source_fps':fps, 'analysis_hz':ANALYSIS_FPS,'render_size':SIZE,
                    'profile':str(PROFILE),'segmentation':'Mapillary static majority vote',
                    'manual_corrections':False,'metric_calibration':False})
        layers = static_layers(name, video, begin, out)
        if not (out/'progress.json').exists() or json.loads((out/'progress.json').read_text())['stage'] != 'render':
            analyze(name, video, begin, end, out, profile, layers, fps, total_frames)
        render(name, video, begin, end, out, layers, fps, total_frames)
        log(name, 'complete', out/f'{name}.mp4')


if __name__ == '__main__':
    main()
