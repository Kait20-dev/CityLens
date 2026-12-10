"""Export completed scene analysis before consulting any organiser reference values."""
import argparse
from collections import Counter
import csv
import json
from pathlib import Path
import sqlite3
import subprocess

import cv2 as cv
import imageio_ffmpeg
import numpy as np


def main():
    ap=argparse.ArgumentParser();ap.add_argument('--root',default='dataset.local/scene05/full');args=ap.parse_args()
    root=Path(args.root);progress=json.loads((root/'progress.json').read_text())
    if not progress['complete']:raise RuntimeError('Full run incomplete; reference comparison forbidden')
    with sqlite3.connect(root/'analysis.sqlite3') as db:
        rows=[json.loads(x[0]) for x in db.execute('select record from frames order by sample')]
    fps=progress['fps'];expected=round(progress['duration']*fps)
    if len(rows)!=expected:raise RuntimeError(f'Expected {expected} records, got {len(rows)}')
    if [r['source_frame'] for r in rows]!=list(range(0,27000,round(30/fps))):raise RuntimeError('Non-contiguous source sampling')
    events=[e for r in rows for e in r['events']]
    valid=np.array([r['observation_valid'] for r in rows]);occupancy=np.array([r['occupancy'] if r['occupancy'] is not None else np.nan for r in rows])
    times=np.array([r['source_time_s'] for r in rows]);duration=progress['duration']
    intervals=np.diff(np.r_[times,duration]);observed=float(intervals[valid].sum())
    counts={line:{direction:sum(e['line']==line and e['direction']==direction for e in events) for direction in ('forward','backward')} for line in ('organizer_stroke','mid_gate')}
    summary=dict(scene='05',implementation='Python YOLOX-X CUDA FP32 + ByteTrackDt + cached Mapillary',
        source_interval_s=[0,duration],sample_count=len(rows),inference_fps=fps,
        valid_observation_seconds=observed,recording_seconds=duration,
        mean_occupancy=float(np.nansum(occupancy*intervals)/observed) if observed else None,
        peak_occupancy=int(np.nanmax(occupancy)) if valid.any() else None,
        crossings=counts,mean_processing_ms=float(np.mean([r['processing_ms'] for r in rows])),
        p95_processing_ms=float(np.percentile([r['processing_ms'] for r in rows],95)),
        wall_s=progress['wall_s'],pipeline_fps=len(rows)/progress['wall_s'],
        image_quality_scope='Python subset of OpenCvVisibility; not detector precision/recall',
        metric_calibration='pending',reference_values_used_for_inference=False,
        zone_scope='image-space organiser section; lower end clipped by image boundary',
        crossing_definition='observed finite-line transitions of confirmed person tracks; repeated crossings allowed',
        caveats=['No ID-switch ground truth','Low-confidence detections without confirmed tracks do not contribute to occupancy',
                 'Static segmentation has prediction errors','No motion-based rejection of stationary people'])
    (root/'summary.json').write_text(json.dumps(summary,indent=2))
    with (root/'detections.jsonl').open('w') as detections,(root/'tracks.jsonl').open('w') as tracks,(root/'observations.csv').open('w',newline='') as observations:
        writer=csv.writer(observations);writer.writerow(['source_time_s','occupancy','observation_valid','image_bad_fraction','image_issues'])
        for r in rows:
            detections.write(json.dumps({'source_time_s':r['source_time_s'],'source_frame':r['source_frame'],**r['detections']})+'\n')
            tracks.write(json.dumps({'session':r['session'],'source_time_ms':r['source_time_s']*1000,'tracks':r['tracks']})+'\n')
            writer.writerow([r['source_time_s'],r['occupancy'],r['observation_valid'],r['image_bad_fraction'],','.join(r['image_issues'])])
    with (root/'events.jsonl').open('w') as stream:
        for event in events:stream.write(json.dumps(event)+'\n')
    with (root/'flow-per-minute.csv').open('w',newline='') as stream:
        writer=csv.writer(stream);writer.writerow(['start_s','end_s','observed_s','line','forward','backward','both_per_minute'])
        for minute in range(15):
            a,b=minute*60,(minute+1)*60
            exposure=float(np.sum(np.maximum(0,np.minimum(times+intervals,b)-np.maximum(times,a))*valid))
            for line in counts:
                selected=Counter(e['direction'] for e in events if e['line']==line and a<=e['source_time_s']<b)
                writer.writerow([a,b,exposure,line,selected['forward'],selected['backward'],sum(selected.values())*60/exposure if exposure else None])
    # Independent contiguous H.264 chunks also survive interruptions.
    parts=sorted((root/'chunks').glob('*.mp4'))
    concat=root/'concat.txt';concat.write_text(''.join("file '"+str(p.resolve()).replace('\\','/').replace("'","'\\''")+"'\n" for p in parts),encoding='utf-8')
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(),'-y','-v','error','-f','concat','-safe','0','-i',str(concat),'-c','copy','-movflags','+faststart',str(root/'processed.mp4')],check=True)
    cap=cv.VideoCapture(str(root/'processed.mp4'));n=int(cap.get(cv.CAP_PROP_FRAME_COUNT));rate=cap.get(cv.CAP_PROP_FPS);cap.release()
    if n!=expected or abs(n/rate-duration)>.05:raise RuntimeError('Rendered video duration/frame mismatch')
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(),'-v','error','-xerror','-i',str(root/'processed.mp4'),'-f','null','-'],check=True)
    (root/'video-validation.json').write_text(json.dumps(dict(frames=n,fps=rate,duration_s=n/rate,codec='H.264',pixel_format='yuv420p'),indent=2))
    print(json.dumps(summary))


if __name__=='__main__':main()
