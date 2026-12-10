"""Paired short CUDA probes. Select on tune only; write private predictions locally."""
import argparse
import copy
import json
from pathlib import Path
import sys
import time

import cv2 as cv
import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from citylens_vision.pipeline import FrameProcessor, load_scene
from citylens_vision.metrics import match_points, prf


def evaluate(detections,gts,threshold):
    totals=np.zeros(3,int)
    for g in gts:
        boxes,scores= detections[g['meta']['t']]
        boxes=boxes[scores>=threshold]
        x,y,w,h=g['meta']['crop']
        points=np.array([p['xy'] for p in g['points'] if p['class']=='person']).reshape(-1,2)
        match=match_points(boxes-np.array([x,y,x,y]),points,(w,h),g.get('ignore',[]))
        totals += [match.tp,match.fp,match.fn]
    p,r,f=prf(*totals)
    return dict(confidence=threshold,tp=int(totals[0]),fp=int(totals[1]),fn=int(totals[2]),precision=p,recall=r,f1=f)


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--split',default='tune',choices=['tune','test'])
    ap.add_argument('--selected',action='store_true')
    ap.add_argument('--dfine',action='store_true')
    args=ap.parse_args()
    root=Path('dataset.local/quality-recovery');root.mkdir(exist_ok=True)
    gts=[json.loads(p.read_text()) for p in sorted(Path('dataset.local/advanced-private/private/gt_shibuya').glob(f'*_{args.split}_*/gt.json'))]
    frames={}
    cap=cv.VideoCapture('dataset.local/Screencast From 2026-12-10 17-29-40.mp4')
    for t in sorted(set(g['meta']['t'] for g in gts)):
        cap.set(cv.CAP_PROP_POS_MSEC,t*1000);ok,frame=cap.read()
        if not ok:raise RuntimeError(f'Cannot read {t}')
        frames[t]=frame[162:1918,:3120].copy()
    cap.release()
    baseline=json.loads(Path('research/advanced_vision/configs/baseline_cuda.json').read_text())
    variants=[('baseline',640,640,.25,'m','none'),('m_input960',960,640,.25,'m','none'),
              ('x_input640',640,640,.25,'x','none'),('m_smalltiles',640,480,.35,'m','none'),
              ('m_overlap35',640,640,.35,'m','none'),('m_input800',800,640,.35,'m','none'),
              ('m_clahe',800,640,.35,'m','clahe'),('m_gamma',800,640,.35,'m','gamma'),
              ('m_contrast',800,640,.35,'m','local_contrast')]
    if args.selected:
        fixed=json.loads((root/'selected-profile.json').read_text())
        profiles=[('baseline',baseline),('selected',fixed)]
    else:
        profiles=[]
        for name,size,tile,overlap,model,prep in variants:
            profile=copy.deepcopy(baseline);profile['name']=name
            profile['detector'].update(file=f'yolox_{model}_dyn.onnx',input_size=size,max_batch=4)
            profile['tiling']['bands']=[dict(y0=0.,y1=1.,tile=tile,overlap=overlap)]
            profile['preprocess']=prep
            profiles.append((name,profile))
    if args.dfine:
        profile=copy.deepcopy(baseline)
        profile['name']='dfine_m'
        profile['detector'].update(family='detr',file='dfine_m_obj2coco_640.onnx',device='cuda_shape',input_size=640,max_batch=1)
        profiles=[('dfine_m',profile)]
    results=[]
    for name,profile in profiles:
        infer_profile=copy.deepcopy(profile);infer_profile['thresholds']['conf']=.08 if not args.selected else profile['thresholds']['conf']
        start=time.perf_counter()
        proc=FrameProcessor(infer_profile,'dataset.local/models',3120,1756,load_scene(None,3120,1756),threads=2)
        predictions={};all_dets={}
        for t,frame in frames.items():
            dets=proc.detect(frame)
            person=dets.classes==0
            boxes=dets.boxes[person]*np.array([1920/3120,1080/1756]*2)
            predictions[t]=(boxes,dets.scores[person]);all_dets[str(t)]=dict(boxes=dets.boxes.tolist(),scores=dets.scores.tolist(),classes=dets.classes.tolist())
        scores=[evaluate(predictions,gts,c) for c in ([profile['thresholds']['conf']] if args.selected else [.08,.1,.12,.15,.18,.2,.25,.3])]
        record=dict(name=name,profile=profile,split=args.split,scores=scores,elapsed_s=time.perf_counter()-start)
        results.append(record)
        (root/f'{args.split}-{name}-detections.json').write_text(json.dumps(all_dets))
        result_file=root/f'{args.split}{"-dfine" if args.dfine else ""}-results.json'
        result_file.write_text(json.dumps(results,indent=2))
        best=max(scores,key=lambda s:(s['precision']>=.85 and s['recall']>=.7,s['f1']))
        print(name,json.dumps(best),flush=True)
        del proc
    if not args.selected:
        candidates=[(s,r) for r in results for s in r['scores']]
        score,record=max(candidates,key=lambda item:(item[0]['precision']>=.85 and item[0]['recall']>=.7,item[0]['f1']))
        profile=copy.deepcopy(record['profile']);profile['thresholds']['conf']=score['confidence']
        profile['name']='RECOVERY-'+record['name']
        profile['tracker']['params'].update(high_thr=max(.18,score['confidence']),new_track_thr=max(.18,score['confidence']),low_thr=min(.1,score['confidence']))
        (root/('dfine-selected-profile.json' if args.dfine else 'selected-profile.json')).write_text(json.dumps(profile,indent=2))
        print('SELECTED',profile['name'],score,flush=True)


if __name__=='__main__':main()
