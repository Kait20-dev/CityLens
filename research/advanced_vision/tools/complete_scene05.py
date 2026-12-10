"""Complete exports/calibration/reference comparison only after all 900 source seconds."""
import json
from pathlib import Path
import subprocess
import sys
import time

import cv2 as cv
import numpy as np


def main():
    scene=Path('dataset.local/scene05');root=scene/'full'
    while True:
        try:
            progress=json.loads((root/'progress.json').read_text())
            if progress['complete']:break
        except (FileNotFoundError,json.JSONDecodeError):pass
        time.sleep(10)
    tools=Path(__file__).resolve().parent
    subprocess.run([sys.executable,str(tools/'finalize_scene05.py')],check=True)
    summary=json.loads((root/'summary.json').read_text())
    (root/'completion-status.json').write_text(json.dumps({'stage':'calibration','reference_read':False}))
    video=json.loads((scene/'source.json').read_text(encoding='utf-8'))['video']
    inputs=root/'calibration-input';inputs.mkdir(exist_ok=True)
    cap=cv.VideoCapture(video)
    try:
        for t in np.linspace(0,899,15):
            cap.set(cv.CAP_PROP_POS_MSEC,float(t)*1000);ok,frame=cap.read()
            if ok:cv.imwrite(str(inputs/f'frame-{t:06.1f}.jpg'),frame)
    finally:cap.release()
    with (root/'tracks.jsonl').open() as src,(inputs/'tracks.jsonl').open('w') as dst:
        for i,line in enumerate(src):
            record=json.loads(line);record['frame']=i
            for track in record['tracks']:
                track['bbox']=[v*(1920/1919 if k%2==0 else 1080/1079) for k,v in enumerate(track['bbox'])]
            dst.write(json.dumps(record)+'\n')
    # Bound nonlinear optimisation cost with independent, spatially diverse tracks.
    # Full detections/traces remain untouched; only calibration input is thinned.
    sys.path.insert(0,'research/calibration')
    from citylens_calib.observations import load_tracks_jsonl,filter_people,filter_vehicles
    from collections import defaultdict
    boxes=load_tracks_jsonl(inputs/'tracks.jsonl',(1920,1080))
    selected=set();selection={}
    for kind,eligible,limit in [('person',filter_people(boxes,(1920,1080)),24),
                                 ('car',filter_vehicles(boxes,(1920,1080)),20)]:
        grouped=defaultdict(list)
        for b in eligible:grouped[b.track].append(b)
        candidates={key:np.array([np.median([b.foot[0] for b in bs])/1920,
                                   np.median([b.foot[1] for b in bs])/1080,
                                   np.median([b.frame for b in bs])/4500]) for key,bs in grouped.items()}
        chosen=[]
        if candidates:
            chosen=[max(candidates,key=lambda key:len(grouped[key]))]
            while len(chosen)<min(limit,len(candidates)):
                chosen.append(max((key for key in candidates if key not in chosen),
                                  key=lambda key:min(np.linalg.norm(candidates[key]-candidates[old]) for old in chosen)))
        selected.update(chosen);selection[kind]={'eligible_independent_tracks':len(grouped),'selected_tracks':len(chosen)}
    lines=(inputs/'tracks.jsonl').read_text().splitlines()
    with (inputs/'tracks.jsonl').open('w') as dst:
        for line in lines:
            record=json.loads(line)
            record['tracks']=[t for t in record['tracks'] if f"{record['session']}:{t['id']}" in selected]
            dst.write(json.dumps(record)+'\n')
    (inputs/'selection.json').write_text(json.dumps({'method':'quality filters then farthest-point coverage in image/time; no reference values',**selection},indent=2))
    command=[sys.executable,'-c',"import sys;sys.path.insert(0,'research/calibration');from citylens_calib.cli import main;raise SystemExit(main(sys.argv[1:]))",
             'calibrate','--frames',str(inputs),'--tracks',str(inputs/'tracks.jsonl'),
             '--region-mask',str(root/'usable-mask.png'),'--camera-id','scene05','--zone-id','organizer-segment',
             '--space-type','sidewalk','--bootstrap','30','--out',str(root/'calibration')]
    with (root/'calibration.log').open('w') as log:
        result=subprocess.run(command,stdout=log,stderr=subprocess.STDOUT)
    calibration_file=root/'calibration/calibration.json'
    calibration=json.loads(calibration_file.read_text()) if calibration_file.exists() else {'status':'unavailable','reason':'calibration_process_failed','exit_code':result.returncode}
    raw_status=calibration.get('status','unavailable')
    conflicts=[note for note in calibration.get('notes',[]) if note.startswith(('outvoted_','disagrees_with_')) or note=='vehicle_scale_inconsistent']
    metric_ok=raw_status=='valid' and not conflicts
    summary['calibration_module_status']=raw_status
    summary['independent_evidence_conflicts']=conflicts
    summary['metric_calibration']='unconfirmed' if raw_status=='valid' and conflicts else raw_status
    summary['calibration_reason']=calibration.get('reason')
    summary['dimensions']=calibration.get('dimensions') if metric_ok else None
    summary['metric_ranges']=calibration.get('ranges') if metric_ok else None
    summary['density_people_m2']=None;summary['specific_flow_people_s_m']=None
    if metric_ok:
        dimensions=calibration['dimensions'];area=dimensions.get('area_m2');width=dimensions.get('width_m')
        if area and area>0:summary['density_people_m2']=summary['mean_occupancy']/area
        if width and width>0:summary['specific_flow_people_s_m']=sum(summary['crossings']['organizer_stroke'].values())/summary['valid_observation_seconds']/width
    else:
        for name in ('birdseye.jpg','overlay.jpg'):
            p=root/'calibration'/name
            if p.exists():p.rename(p.with_name('diagnostic-unaccepted-'+name))
    (root/'summary.json').write_text(json.dumps(summary,indent=2))
    subprocess.run([sys.executable,str(tools/'render_scene05_metrics.py')],check=True)
    # Freeze all computed outputs before opening the reference workbook.
    (root/'calculation-frozen.json').write_text(json.dumps({'complete':True,'source_seconds':900,'reference_read':False,'metric_status':summary['metric_calibration']}))
    from openpyxl import load_workbook
    workbooks=sorted(p for p in Path(video).parent.parent.glob('*.xlsx') if not p.name.startswith('~$'))
    if len(workbooks)!=1:raise RuntimeError('Expected one workbook adjacent to the source scene folders')
    workbook=load_workbook(workbooks[0],read_only=True,data_only=True)
    reference=None
    try:
        for row in workbook.active.iter_rows(min_row=2,max_col=5,values_only=True):
            name=str(row[0]).strip()
            if name.split()[-1:] in (['5'],['05']):
                reference={'width_m':float(row[2]),'length_m':float(row[3]),'people_15min':float(row[4])};break
    finally:workbook.close()
    if reference is None:raise RuntimeError('Scene 05 reference row not found')
    calculated=sum(summary['crossings']['organizer_stroke'].values());truth=reference['people_15min']
    comparison=dict(scene='05',source_interval_s=[0,900],reference=reference,calculated_people_crossings=calculated,
                    signed_error=calculated-truth,absolute_error=abs(calculated-truth),relative_error_percent=abs(calculated-truth)/truth*100 if truth else None,
                    measurement='both directions across registered organiser stroke, restricted to visible study zone',
                    caveats=['Organiser repeated-crossing convention is not documented','Zone extends beyond image; full reference length/area cannot be directly equated to visible-mask geometry'],
                    dimensions_error=None,reference_not_used_for_calibration=True)
    (root/'reference-comparison.json').write_text(json.dumps(comparison,indent=2))
    (root/'completion-status.json').write_text(json.dumps({'stage':'complete','reference_read':True,'metric_status':summary['metric_calibration']}))
    print(json.dumps({'summary':summary,'comparison':comparison}),flush=True)


if __name__=='__main__':main()
