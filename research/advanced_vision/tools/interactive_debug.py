"""Interactive local CUDA vision debug. No render queue, network or production changes."""

import argparse
from collections import defaultdict, deque
import json
import queue
from pathlib import Path
import sys
import threading
import time
import traceback
import secrets

import cv2 as cv
import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from citylens_vision.pipeline import FrameProcessor, load_profile, load_scene
from citylens_vision.debug_layers import ground_layers, VisibilityDebug
from citylens_vision.render import COLORS
from citylens_vision.types import CLASS_NAMES


TITLE = "CityLens | Interactive Vision Debug"


def draw(frame, dets, tracks, trails, layers, quality, state, info):
    width = min(1600, frame.shape[1])
    scale = width/frame.shape[1]
    out = cv.resize(frame,(width,round(frame.shape[0]*scale)),interpolation=cv.INTER_AREA)
    h,w = out.shape[:2]
    if not state["original"]:
        if state["segmentation"] and layers:
            for name,color in [("road",(180,90,20)),("obstacles",(110,70,150)),
                               ("sidewalk",(50,190,70)),("crosswalk_candidates",(220,210,20))]:
                mask = cv.resize(layers[name],(w,h),interpolation=cv.INTER_NEAREST)>0
                out[mask] = (.76*out[mask]+.24*np.array(color)).astype(np.uint8)
            contours,_=cv.findContours(cv.resize(layers["pedestrian_candidate"],(w,h),
                interpolation=cv.INTER_NEAREST),cv.RETR_EXTERNAL,cv.CHAIN_APPROX_SIMPLE)
            cv.drawContours(out,contours,-1,(80,230,150),1,cv.LINE_AA)
        if state["quality"] and quality is not None:
            mask=cv.resize(quality[0],(w,h),interpolation=cv.INTER_NEAREST)>0
            out[mask]=(.55*out[mask]+.45*np.array([30,30,230])).astype(np.uint8)
        if state["trajectories"]:
            for tr in tracks:
                points=[(round(x*scale),round(y*scale)) for _,x,y in trails[tr.tid]]
                if len(points)>1:
                    cv.polylines(out,[np.array(points,np.int32)],False,(0,220,240),1,cv.LINE_AA)
        if state["detections"]:
            # Low-confidence observations without a confirmed ID remain visible
            # as small corner marks; they are not invented tracks.
            for box,cls in zip(dets.boxes,dets.classes):
                x1,y1,x2,y2=np.rint(box*scale).astype(int)
                color=COLORS[CLASS_NAMES[int(cls)]]
                cv.line(out,(x1,y1),(min(x1+5,x2),y1),color,1)
                cv.line(out,(x2,y2),(max(x1,x2-5),y2),color,1)
            for tr in tracks:
                x1,y1,x2,y2=np.rint(tr.box*scale).astype(int)
                color=COLORS[CLASS_NAMES[tr.cls]]
                cv.rectangle(out,(x1,y1),(x2,y2),color,1,cv.LINE_AA)
                cv.circle(out,((x1+x2)//2,y2),2,color,-1,cv.LINE_AA)
                text=str(tr.tid)
                cv.putText(out,text,(x1,max(14,y1-3)),cv.FONT_HERSHEY_SIMPLEX,.38,(0,0,0),3,cv.LINE_AA)
                cv.putText(out,text,(x1,max(14,y1-3)),cv.FONT_HERSHEY_SIMPLEX,.38,color,1,cv.LINE_AA)
    rows=[f"CityLens | {info.get('label','YOLOX-M CUDA FP32')} / ByteTrackDt",
          f"{info['time']:06.2f}s | {info['fps']:.2f} comparison FPS | source {frame.shape[1]}x{frame.shape[0]} | B baseline/recovery",
          f"Observed detections: {len(dets)}  | confirmed visible tracks: {len(tracks)}  | "+("PAUSED" if state["paused"] else "RUNNING"),
          "Space pause | N next | B compare SAME frame | T ground preview | 1 boxes | 2 trails | 3 surfaces | 4 visibility | 5 original | Esc",
          "Surfaces: green sidewalk | cyan crosswalk prediction | blue road | violet obstacles",
          info.get("segmentation","Segmentation loading"),
          "Visibility: "+(", ".join(quality[1]) if quality and quality[1] else "no flagged cells")+" (Python diagnostic)"]
    people=int(np.sum(dets.classes==0))
    vehicles=int(np.sum(np.isin(dets.classes,[1,2,3,4,5])))
    rows[2]+=f" | people {people} | vehicles {vehicles}"
    panel=np.zeros((len(rows)*22+14,w,3),np.uint8)
    panel[:]=(25,28,33)
    for i,text in enumerate(rows):
        cv.putText(panel,text,(12,22+i*22),cv.FONT_HERSHEY_SIMPLEX,.48,(225,230,235),1,cv.LINE_AA)
    return np.vstack([panel,out])


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("video")
    ap.add_argument("--profile",default="research/advanced_vision/configs/extreme_cuda.json")
    ap.add_argument("--models-dir",default="dataset.local/models")
    ap.add_argument("--segmentation-model",default="dataset.local/models/segmentation/semantic-segmentation-adas-0001.xml")
    ap.add_argument("--start",type=float,default=32)
    ap.add_argument("--end",type=float,default=103)
    ap.add_argument("--crop",default="0,162,3120,1756")
    ap.add_argument("--paused",action="store_true")
    ap.add_argument("--baseline",default="research/advanced_vision/configs/baseline_cuda.json")
    ap.add_argument("--cache-dir",default="dataset.local/interactive-debug")
    ap.add_argument("--title",default=TITLE)
    ap.add_argument("--ground-preview",action='store_true')
    args=ap.parse_args()
    crop=tuple(map(int,args.crop.split(',')))
    profile=load_profile(args.profile)
    global_title=args.title
    output=Path(args.cache_dir);output.mkdir(parents=True,exist_ok=True)
    stop=threading.Event(); requests=queue.Queue(maxsize=1); results=queue.Queue(maxsize=1)
    shared={"segmentation":"Automatic segmentation loading in background"}
    layers={}; trails_by_profile={k:defaultdict(deque) for k in ('baseline','recovery')}
    active='recovery'
    state=dict(paused=args.paused,detections=True,trajectories=True,segmentation=True,quality=True,original=False)

    def segmentation():
        try:
            semantic_cache=output/'mapillary-ground.npz'
            if semantic_cache.exists():
                with np.load(semantic_cache) as data:
                    layers.update({k:data[k] for k in data.files})
                shared['segmentation']='Mapillary semantic prediction: crosswalks INCLUDED in pedestrian mask'
                return
            layers.update(ground_layers(args.video,crop,args.segmentation_model,
                          output/'ground-v1.npz',shared))
            shared['segmentation']='Automatic sidewalk; crosswalk candidates are UNVERIFIED'
        except Exception as exc:
            shared['segmentation']=f'Segmentation unavailable: {exc}'
            traceback.print_exc()

    def worker():
        cap=cv.VideoCapture(args.video)
        try:
            if not cap.isOpened(): raise RuntimeError('Cannot open source')
            sw,sh=int(cap.get(cv.CAP_PROP_FRAME_WIDTH)),int(cap.get(cv.CAP_PROP_FRAME_HEIGHT))
            x,y,w,h=crop
            if min(x,y)<0 or min(w,h)<=0 or x+w>sw or y+h>sh: raise ValueError('Invalid crop')
            cap.set(cv.CAP_PROP_POS_MSEC,args.start*1000)
            profiles={'baseline':load_profile(args.baseline),'recovery':profile}
            def processors():
                return {name:FrameProcessor(p,args.models_dir,w,h,load_scene(None,w,h),threads=2)
                        for name,p in profiles.items()}
            procs=processors()
            visibility=VisibilityDebug()
            while not stop.is_set():
                try: command=requests.get(timeout=.1)
                except queue.Empty: continue
                if command is None: break
                reset=False
                if command!='next':
                    cap.set(cv.CAP_PROP_POS_MSEC,float(command)*1000)
                    procs=processors()
                    visibility=VisibilityDebug();reset=True
                ok,frame=cap.read()
                t=cap.get(cv.CAP_PROP_POS_MSEC)/1000
                if not ok or t>=args.end:
                    results.put(('end',None));continue
                frame=frame[y:y+h,x:x+w].copy()
                tick=time.perf_counter()
                alternatives={}
                for name,proc in procs.items():
                    dets,tracks,_=proc.step(frame,t)
                    alternatives[name]=(dets,tracks)
                elapsed=time.perf_counter()-tick
                results.put(('frame',(frame,alternatives,t,elapsed,visibility.assess(frame,t),reset)))
        except Exception:
            results.put(('error',traceback.format_exc()))
        finally: cap.release()

    cv.namedWindow(global_title,cv.WINDOW_NORMAL | cv.WINDOW_KEEPRATIO)
    cv.resizeWindow(global_title,1450,950)
    cv.setWindowProperty(global_title,cv.WND_PROP_TOPMOST,1)
    blank=np.zeros((900,1450,3),np.uint8)
    cv.putText(blank,'CityLens: loading YOLOX-M CUDA. First processed frame will appear here.',(40,400),
               cv.FONT_HERSHEY_SIMPLEX,.7,(220,230,235),1,cv.LINE_AA)
    cv.imshow(global_title,blank);cv.waitKey(1)
    threading.Thread(target=segmentation,daemon=True).start()
    threading.Thread(target=worker,daemon=True).start()
    requests.put('next');pending=True; current=None; last_time=args.start; seek=None
    layer_mtime=0;preview_time=0;last_layer_check=0
    raised=False
    topview=args.ground_preview;session=secrets.token_hex(6)
    try:
        while not stop.is_set():
            now=time.monotonic()
            if now-last_layer_check>2:
                last_layer_check=now
                semantic_cache=output/'mapillary-ground.npz'
                if semantic_cache.exists() and semantic_cache.stat().st_mtime!=layer_mtime:
                    try:
                        with np.load(semantic_cache) as data:
                            layers.update({k:data[k] for k in data.files})
                        layer_mtime=semantic_cache.stat().st_mtime
                        shared['segmentation']='Mapillary semantic prediction: crosswalks INCLUDED in pedestrian mask'
                    except (OSError,ValueError): pass
            try:
                kind,data=results.get_nowait();pending=False
                if kind=='error': raise RuntimeError(data)
                if kind=='end': state['paused']=True
                else:
                    frame,alternatives,t,elapsed,quality,reset=data
                    for name,(dets,tracks) in alternatives.items():
                        trails=trails_by_profile[name]
                        if reset: trails.clear()
                        for tr in tracks:
                            hist=trails[tr.tid];px=(tr.box[0]+tr.box[2])/2;py=tr.box[3]
                            if hist and (t-hist[-1][0]>.35 or np.hypot(px-hist[-1][1],py-hist[-1][2])>max(10,(tr.box[3]-tr.box[1])*.6)):
                                hist.clear()
                            hist.append((t,px,py))
                            while hist and t-hist[0][0]>2.5: hist.popleft()
                        for tid in list(trails):
                            if trails[tid] and t-trails[tid][-1][0]>2.5: del trails[tid]
                    current=(frame,alternatives,quality,dict(time=t,fps=1/max(elapsed,1e-6)))
                    last_time=t
                    shared['last_time']=t
                    with (output/'calibration-tracks.jsonl').open('a',encoding='utf-8') as journal:
                        records=[]
                        for tr in alternatives['recovery'][1]:
                            x0,y0,x1,y1=map(float,tr.box)
                            records.append({'id':tr.tid,'class':CLASS_NAMES[tr.cls],'score':float(tr.score),
                                            'bbox':[x0/frame.shape[1],y0/frame.shape[0],(x1-x0)/frame.shape[1],(y1-y0)/frame.shape[0]]})
                        journal.write(json.dumps({'session':session,'source_time_ms':t*1000,'tracks':records})+'\n')
                    (output/'state.json').write_text(json.dumps({'time':t,'profiles':{k:dict(detections=len(v[0]),tracks=len(v[1])) for k,v in alternatives.items()},'cuda':True,'paused':state['paused']}))
            except queue.Empty: pass
            if current:
                frame,alternatives,quality,info=current
                dets,tracks=alternatives[active]
                trails=trails_by_profile[active]
                info['label']=('BASELINE YOLOX-M' if active=='baseline' else profile['name'])+' CUDA FP32'
                vis=draw(frame,dets,tracks,trails,layers,quality,state,{**info,**shared})
                cv.imshow(global_title,vis)
                if not raised:
                    cv.setWindowProperty(global_title,cv.WND_PROP_TOPMOST,0)
                    raised=True
                if now-preview_time>2:
                    cv.imwrite(str(output/'current-frame.jpg'),vis)
                    preview_time=now
                if topview and (output/'birdseye-preview.png').exists():
                    preview=cv.imread(str(output/'birdseye-preview.png'))
                    rectification=json.loads((output/'rectification.json').read_text())
                    matrix=np.array(rectification['image_to_preview'],float)
                    for tr in tracks:
                        foot=np.array([[(tr.box[0]+tr.box[2])/2,tr.box[3]]],np.float64)
                        point=cv.perspectiveTransform(foot[None],matrix)[0,0]
                        if np.isfinite(point).all() and 0<=point[0]<preview.shape[1] and 65<=point[1]<preview.shape[0]:
                            px=tuple(np.rint(point).astype(int));cv.circle(preview,px,4,(230,230,230),-1)
                            cv.putText(preview,str(tr.tid),(px[0]+5,px[1]),cv.FONT_HERSHEY_SIMPLEX,.4,(255,255,255),1)
                    cv.imshow(global_title+' | Unverified Ground Preview',preview)
            key=cv.waitKeyEx(15)
            if key==27 or cv.getWindowProperty(global_title,cv.WND_PROP_VISIBLE)<1: break
            if key==32: state['paused']=not state['paused']
            if key in (ord('b'),ord('B')): active='baseline' if active=='recovery' else 'recovery'
            if key in (ord('t'),ord('T')):
                topview=not topview
                if not topview:
                    try: cv.destroyWindow(global_title+' | Unverified Ground Preview')
                    except cv.error: pass
            if key in (ord('1'),ord('2'),ord('3'),ord('4'),ord('5')):
                name=('detections','trajectories','segmentation','quality','original')[key-ord('1')]
                state[name]=not state[name]
            if key in (2555904,2424832):
                seek=max(args.start,min(args.end-.1,last_time+(5 if key==2555904 else -5)))
            if not pending and (seek is not None or not state['paused'] or key in (ord('n'),ord('N'))):
                requests.put(seek if seek is not None else 'next');seek=None;pending=True
    finally:
        stop.set();cv.destroyAllWindows()


if __name__=='__main__': main()
