"""Scene 05: source-time analysis, transactional resume and incremental H.264 preview."""
import argparse
from collections import Counter, defaultdict, deque
import hashlib
import json
from pathlib import Path
import pickle
import sqlite3
import sys
import time

import cv2 as cv
import imageio_ffmpeg
import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from citylens_vision.pipeline import FrameProcessor, load_scene
from citylens_vision.debug_layers import VisibilityDebug
from citylens_vision.types import CLASS_NAMES
from citylens_vision.render import COLORS


def file_hash(path):
    with Path(path).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()


class Crossings:
    def __init__(self):self.previous={};self.events=[]

    def update(self,tracks,t,lines,zone):
        events=[]
        for tr in tracks:
            if tr.cls!=0:continue
            point=np.array([(tr.box[0]+tr.box[2])/2,tr.box[3]],float)
            for line in lines:
                distance=line._signed(point)
                if abs(distance)<line.hysteresis_px:continue
                key=(line.name,tr.tid);old=self.previous.get(key)
                self.previous[key]=(distance,point,t)
                if old is None or distance*old[0]>=0 or t-old[2]>.8:continue
                ratio=-old[0]/(distance-old[0]);hit=old[1]+ratio*(point-old[1])
                a,b=np.array(line.a),np.array(line.b);d=b-a
                u=float((hit-a)@d/max(d@d,1e-9))
                if not 0<=u<=1 or not zone.contains(tuple(hit)):continue
                event=dict(line=line.name,track_id=tr.tid,direction='forward' if distance>0 else 'backward',
                           source_time_s=float(old[2]+ratio*(t-old[2])),point_px=hit.tolist())
                self.events.append(event);events.append(event)
        # A long-lost ID cannot later bridge an unobserved crossing.
        self.previous={k:v for k,v in self.previous.items() if t-v[2]<4}
        return events


def overlay(frame,dets,tracks,layers,zone,lines,counter,occupancy,quality,t,fps,trails,precision):
    out=frame.copy();h,w=out.shape[:2]
    for name,color in [('road',(150,80,25)),('sidewalk',(45,180,65)),('crosswalk_candidates',(190,200,25)),('obstacles',(100,55,130))]:
        mask=cv.resize(layers[name],(w,h),interpolation=cv.INTER_NEAREST)>0
        out[mask]=(.82*out[mask]+.18*np.array(color)).astype(np.uint8)
    bad=cv.resize(quality[0],(w,h),interpolation=cv.INTER_NEAREST)>0
    out[bad]=(.65*out[bad]+.35*np.array([20,20,230])).astype(np.uint8)
    cv.polylines(out,[np.rint(zone.polygon).astype(np.int32)],True,(0,240,240),2,cv.LINE_AA)
    for line in lines:
        a,b=tuple(map(round,line.a)),tuple(map(round,line.b));cv.line(out,a,b,(0,80,255),2,cv.LINE_AA)
        count=Counter(e['direction'] for e in counter.events if e['line']==line.name)
        cv.putText(out,f"{line.name} +{count['forward']} -{count['backward']}",(a[0]-180,a[1]-10),cv.FONT_HERSHEY_SIMPLEX,.5,(0,100,255),1,cv.LINE_AA)
    for tr in tracks:
        color=COLORS[CLASS_NAMES[tr.cls]];box=np.rint(tr.box).astype(int);x0,y0,x1,y1=box
        cv.rectangle(out,(x0,y0),(x1,y1),color,1,cv.LINE_AA)
        cv.circle(out,((x0+x1)//2,y1),3,color,-1)
        cv.putText(out,str(tr.tid),(x0,max(16,y0-4)),cv.FONT_HERSHEY_SIMPLEX,.45,(0,0,0),3,cv.LINE_AA)
        cv.putText(out,str(tr.tid),(x0,max(16,y0-4)),cv.FONT_HERSHEY_SIMPLEX,.45,color,1,cv.LINE_AA)
        points=np.array([(round(x),round(y)) for _,x,y in trails.get(tr.tid,[])],np.int32)
        if len(points)>1:cv.polylines(out,[points],False,(0,220,235),1,cv.LINE_AA)
    rows=[f'CityLens | Scene 05 | YOLOX-X CUDA {precision} + ByteTrackDt | source {t:.2f}s / 900s',
          f'Inference cadence {fps:g} Hz | observed persons in zone: {occupancy} | detections {len(dets)} | visible tracks {len(tracks)}',
          'Image quality (NOT detector accuracy): '+(', '.join(quality[1]) or 'no flagged cells')+' | metric scale: pending/unavailable',
          'Space pause | Esc checkpoint and stop | resume: rerun the same command']
    cv.rectangle(out,(0,0),(w,108),(24,25,30),-1)
    for i,row in enumerate(rows):cv.putText(out,row,(14,23+i*25),cv.FONT_HERSHEY_SIMPLEX,.55,(230,230,235),1,cv.LINE_AA)
    return out


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--out',default='dataset.local/scene05/full')
    ap.add_argument('--duration',type=float,default=900)
    ap.add_argument('--fps',type=float,default=5)
    ap.add_argument('--window',action='store_true')
    ap.add_argument('--profile',default='research/advanced_vision/configs/recovery_cuda.json')
    args=ap.parse_args();root=Path('dataset.local/scene05');out=Path(args.out)
    out.mkdir(parents=True,exist_ok=True);(out/'chunks').mkdir(exist_ok=True)
    video=json.loads((root/'source.json').read_text(encoding='utf-8'))['video']
    profile=json.loads(Path(args.profile).read_text())
    # Counting below uses a separate repeatable finite-line counter, not unique ID totals.
    cap=cv.VideoCapture(video);w,h=int(cap.get(3)),int(cap.get(4));source_fps=cap.get(cv.CAP_PROP_FPS)
    stride=round(source_fps/args.fps)
    if args.fps<=0 or stride<1 or abs(source_fps/stride-args.fps)>.001:raise ValueError('Cadence must divide source FPS')
    maximum=min(round(args.duration*source_fps),int(cap.get(cv.CAP_PROP_FRAME_COUNT)))
    scene=load_scene(root/'scene.json',w,h);zone=scene['zones'][0];lines=scene['lines']
    processor=FrameProcessor(profile,'dataset.local/models',w,h,scene,threads=2)
    with np.load(root/'mapillary-ground.npz') as data:layers={k:data[k] for k in data.files}
    roi=np.zeros((h,w),np.uint8);cv.fillPoly(roi,[np.rint(zone.polygon).astype(np.int32)],1)
    roi_small=cv.resize(roi,(288,192),interpolation=cv.INTER_NEAREST)>0
    useful=roi & cv.resize(layers['pedestrian_candidate'],(w,h),interpolation=cv.INTER_NEAREST)
    cv.imwrite(str(out/'zone-mask.png'),roi*255);cv.imwrite(str(out/'usable-mask.png'),useful*255)
    fingerprint=hashlib.sha256((file_hash(video)+file_hash(Path('dataset.local/models')/profile['detector']['file'])+json.dumps(profile,sort_keys=True)+(root/'scene.json').read_text()+file_hash(root/'mapillary-ground.npz')+str(args.fps)).encode()).hexdigest()
    db=sqlite3.connect(out/'analysis.sqlite3')
    db.execute('PRAGMA journal_mode=WAL');db.execute('PRAGMA synchronous=FULL')
    db.execute('CREATE TABLE IF NOT EXISTS frames(sample INTEGER PRIMARY KEY,t REAL,record TEXT)')
    db.execute('CREATE TABLE IF NOT EXISTS checkpoint(id INTEGER PRIMARY KEY,state BLOB,fingerprint TEXT)');db.commit()
    state=db.execute('SELECT state,fingerprint FROM checkpoint WHERE id=1').fetchone()
    if state:
        if state[1]!=fingerprint:raise ValueError('Input/config changed; use a new output directory')
        saved=pickle.loads(state[0]) # own local checkpoint, never a downloaded artifact
        processor.tracker=saved['tracker'];counter=saved['counter'];visibility=saved['visibility'];trails=saved['trails']
        sample=saved['sample'];source_index=saved['source_index'];wall_total=saved['wall_s']
    else:
        sample=0;source_index=0;wall_total=0.;counter=Crossings();visibility=VisibilityDebug();trails={}
    cap.set(cv.CAP_PROP_POS_FRAMES,source_index)
    writer=None;chunk_start=None;last_checkpoint=source_index/source_fps;start=time.perf_counter();stopped=False
    title='CityLens | Scene 05 Full Pipeline'
    if args.window:cv.namedWindow(title,cv.WINDOW_NORMAL);cv.resizeWindow(title,1440,810)

    def checkpoint(next_index):
        nonlocal writer
        if writer:
            writer.close();writer=None
        saved=dict(tracker=processor.tracker,counter=counter,visibility=visibility,trails=trails,
                   sample=sample,source_index=next_index,wall_s=wall_total+time.perf_counter()-start)
        db.execute('INSERT OR REPLACE INTO checkpoint VALUES(1,?,?)',(pickle.dumps(saved,protocol=5),fingerprint));db.commit()
        status=dict(source_seconds=next_index/source_fps,duration=args.duration,samples=sample,fps=args.fps,
                    wall_s=saved['wall_s'],complete=next_index>=maximum,events=len(counter.events),fingerprint=fingerprint)
        (out/'progress.tmp').write_text(json.dumps(status,indent=2));(out/'progress.tmp').replace(out/'progress.json')
        print(json.dumps(status),flush=True)

    try:
        while source_index<maximum:
            if not cap.grab():raise RuntimeError(f'Unexpected source EOF at {source_index}')
            if source_index%stride:
                source_index+=1;continue
            ok,frame=cap.retrieve()
            if not ok:raise RuntimeError('Decode failed')
            container_time=cap.get(cv.CAP_PROP_POS_MSEC)/1000
            t=max(0.,container_time)  # FFmpeg may expose a negative first-frame preroll.
            if abs(t-source_index/source_fps)>.06:raise RuntimeError('Container/source frame timestamps disagree')
            tick=time.perf_counter();dets,tracks,_=processor.step(frame,t)
            quality=visibility.assess(frame,t)
            bad_fraction=float(np.mean(quality[0][roi_small]>0)) if roi_small.any() else 1.
            occupancy=sum(tr.cls==0 and zone.contains(((tr.box[0]+tr.box[2])/2,tr.box[3])) for tr in tracks)
            valid=bad_fraction<.94
            events=counter.update(tracks,t,lines,zone) if valid else []
            if not valid:counter.previous.clear()
            trace=[]
            for tr in tracks:
                x0,y0,x1,y1=map(float,tr.box);px,py=(x0+x1)/2,y1
                hist=trails.setdefault(tr.tid,deque())
                if hist and (t-hist[-1][0]>.8 or np.hypot(px-hist[-1][1],py-hist[-1][2])>max(10,(y1-y0)*.6)):hist.clear()
                hist.append((t,px,py))
                while hist and t-hist[0][0]>2.5:hist.popleft()
                trace.append(dict(id=tr.tid,**{'class':CLASS_NAMES[tr.cls]},score=float(tr.score),bbox=[x0/w,y0/h,(x1-x0)/w,(y1-y0)/h]))
            trails={tid:hist for tid,hist in trails.items() if hist and t-hist[-1][0]<=2.5}
            record=dict(source_time_s=t,container_time_s=container_time,source_frame=source_index,session='scene05-'+fingerprint[:12],tracks=trace,
                        detections=dict(boxes=dets.boxes.tolist(),scores=dets.scores.tolist(),classes=dets.classes.tolist()),
                        occupancy=occupancy if valid else None,observation_valid=valid,image_bad_fraction=bad_fraction,
                        image_issues=quality[1],events=events,processing_ms=(time.perf_counter()-tick)*1000)
            db.execute('INSERT INTO frames VALUES(?,?,?)',(sample,t,json.dumps(record)))
            vis=overlay(frame,dets,tracks,layers,zone,lines,counter,record['occupancy'],quality,t,args.fps,trails,'FP16' if profile['detector'].get('fp16') else 'FP32')
            if writer is None:
                chunk_start=sample
                writer=imageio_ffmpeg.write_frames(str(out/'chunks'/f'{sample:08d}.mp4'),(w,h),fps=args.fps,
                           codec='libx264',pix_fmt_in='bgr24',pix_fmt_out='yuv420p',output_params=['-preset','veryfast','-crf','21'],macro_block_size=2)
                writer.send(None)
            writer.send(vis)
            sample+=1;source_index+=1
            if args.window:
                cv.imshow(title,vis);key=cv.waitKey(1)
                if key==32:
                    while True:
                        key=cv.waitKey(100)
                        if key in (32,27):break
                if key==27 or cv.getWindowProperty(title,cv.WND_PROP_VISIBLE)<1:
                    stopped=True;checkpoint(source_index);break
            if t-last_checkpoint>=10-1/args.fps:
                checkpoint(source_index);last_checkpoint=t+1/args.fps
                cv.imwrite(str(out/'current.jpg'),vis)
        if not stopped:checkpoint(maximum)
    finally:
        if writer:writer.close()
        cap.release();db.close()
        if args.window:cv.destroyAllWindows()


if __name__=='__main__':main()
