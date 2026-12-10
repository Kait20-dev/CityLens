"""Automatic affine ground rectification, explicitly without a metric scale."""
import argparse
import json
from pathlib import Path
import sys

import cv2 as cv
import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'calibration'))
from citylens_calib.lines import background, extract_segments, find_families


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('video');ap.add_argument('cache')
    args=ap.parse_args()
    root=Path(args.cache)
    with np.load(root/'mapillary-ground.npz') as data:
        layers={k:data[k] for k in data.files}
    cap=cv.VideoCapture(args.video);frames=[]
    try:
        for t in (32,36,40):
            cap.set(cv.CAP_PROP_POS_MSEC,t*1000);ok,f=cap.read()
            if not ok:raise RuntimeError('Missing video frame')
            frames.append(f)
    finally:cap.release()
    frame=background(frames);h,w=frame.shape[:2]
    ground=cv.resize((layers['road']|layers['pedestrian_candidate']),(w,h),interpolation=cv.INTER_NEAREST)
    inner=cv.erode(ground,np.ones((7,7),np.uint8))
    segments=extract_segments(frame,.02)
    keep=[]
    for seg in segments:
        samples=seg[0]+np.linspace(0,1,12)[:,None]*(seg[1]-seg[0])
        coords=np.rint(samples).astype(int)
        coords[:,0]=np.clip(coords[:,0],0,w-1);coords[:,1]=np.clip(coords[:,1],0,h-1)
        if np.mean(inner[coords[:,1],coords[:,0]])>.8:keep.append(seg)
    segments=np.array(keep).reshape(-1,2,2)
    families=find_families(segments,(w,h),max_families=4,min_segments=6,iterations=1800)
    horizontal=[f for f in families if f.role=='horizontal']
    if len(horizontal)<2:raise RuntimeError('Insufficient independent ground vanishing directions')
    diagnostics=[];candidates=[]
    for i,a in enumerate(horizontal):
        for j,b in enumerate(horizontal[i+1:],i+1):
            horizon=np.cross(a.vp,b.vp)
            if abs(horizon[2])<1e-9:continue
            horizon=horizon/horizon[2]
            if abs(horizon[1])<1e-8:continue
            horizon_y=-(horizon[0]*w/2+1)/horizon[1]
            if not -h<horizon_y<h*.45:continue
            # Orthogonal-ground hypothesis, principal point at image centre.
            # This upgrades the affine plane for a readable view, not a measured scale.
            if min(abs(a.vp[2]),abs(b.vp[2]))<1e-9:continue
            va=a.vp[:2]/a.vp[2];vb=b.vp[:2]/b.vp[2]
            center=np.array([(w-1)/2,(h-1)/2])
            f2=-np.dot(va-center,vb-center)
            if not (.35*w)**2<f2<(5*w)**2:continue
            K=np.array([[np.sqrt(f2),0,center[0]],[0,np.sqrt(f2),center[1]],[0,0,1.]])
            axes=[np.linalg.inv(K)@np.r_[v,1.] for v in (va,vb)]
            e1,e2=[v/np.linalg.norm(v) for v in axes]
            normal=np.cross(e1,e2)
            if normal@(np.linalg.inv(K)@np.array([w/2,h-1,1]))<0:normal=-normal
            H=np.linalg.inv(K@np.column_stack((e1,e2,normal)))
            if abs(np.linalg.det(H))<1e-12:continue
            ys,xs=np.where(ground>0)
            select=np.arange(0,len(xs),max(1,len(xs)//12000))
            pts=np.column_stack((xs[select],ys[select])).astype(float)
            denominators=pts@horizon[:2]+1
            sign=np.sign(np.array([w/2,h-1])@horizon[:2]+1)
            good=(denominators*sign>.08)&(pts[:,1]>max(horizon_y+80,h*.22))
            if good.mean()<.5:continue
            warped=cv.perspectiveTransform(pts[good,None,:],H)[:,0]
            lo=np.quantile(warped,.005,axis=0);hi=np.quantile(warped,.995,axis=0)
            extent=hi-lo
            if not np.isfinite(extent).all() or min(extent)<=0:continue
            # A similarity fit only: no invented X/Y aspect ratio or metre unit.
            scale=min(940/extent[0],700/extent[1])
            view=np.array([[scale,0,30-lo[0]*scale],[0,-scale,750+lo[1]*scale],[0,0,1.]])@H
            score=a.support_px+b.support_px
            candidates.append((score,view,horizon,horizon_y,(i,j)))
    if not candidates:raise RuntimeError('No plausible ground horizon; preview withheld')
    _,view,horizon,horizon_y,indices=max(candidates,key=lambda c:c[0])
    colors=np.zeros((h,w,3),np.uint8)
    for name,color in [('road',(130,80,30)),('sidewalk',(60,160,70)),('crosswalk_candidates',(200,190,30))]:
        mask=cv.resize(layers[name],(w,h),interpolation=cv.INTER_NEAREST)>0
        colors[mask]=color
    # Exclude the unstable region near/above the estimated horizon.
    yy,xx=np.indices((h,w));den=xx*horizon[0]+yy*horizon[1]+1
    sign=np.sign(np.array([w/2,h-1])@horizon[:2]+1)
    colors[(den*sign<=.08)|(yy<=max(horizon_y+80,h*.22))]=0
    result=cv.warpPerspective(colors,view,(1000,800),flags=cv.INTER_NEAREST)
    cv.rectangle(result,(0,0),(1000,65),(24,25,29),-1)
    cv.putText(result,'PERSPECTIVE PREVIEW - UNVERIFIED HYPOTHESIS',(20,25),cv.FONT_HERSHEY_SIMPLEX,.6,(240,240,240),1)
    cv.putText(result,'No metric scale. Length, area and angles are unverified.',(20,50),cv.FONT_HERSHEY_SIMPLEX,.5,(160,220,240),1)
    cv.imwrite(str(root/'birdseye-preview.png'),result)
    record={'mode':'automatic_orthogonal_ground_hypothesis','metric_scale':None,'image_size':[w,h],
            'assumptions':['two line families are orthogonal on the ground','principal point at image centre','no lens distortion'],
            'image_to_preview':view.tolist(),'horizon':horizon.tolist(),'horizon_y_at_center':horizon_y,
            'families':[{'role':f.role,'segments':len(f.segments),'vp':f.vp.tolist()} for f in families],
            'selected_families':list(indices),'canvas_size':[1000,800]}
    (root/'rectification.json').write_text(json.dumps(record,indent=2))
    print(json.dumps(record,indent=2))


if __name__=='__main__':main()
