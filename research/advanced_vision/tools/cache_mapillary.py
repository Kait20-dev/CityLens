"""Compute an automatic static street-scene layer, including semantic crosswalks."""
import argparse
import json
from pathlib import Path
import time

import cv2 as cv
import numpy as np
import torch
from transformers import Mask2FormerForUniversalSegmentation, Mask2FormerImageProcessor


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('video', nargs='?')
    ap.add_argument('--images', nargs=3, help='Three raw frames from the same fixed camera')
    ap.add_argument('--model',default='dataset.local/models/mapillary')
    ap.add_argument('--output',default='dataset.local/interactive-debug/mapillary-ground.npz')
    ap.add_argument('--crop',default='0,162,3120,1756')
    ap.add_argument('--samples',default='32,36,40',help='Source times in seconds for static voting')
    args=ap.parse_args()
    torch.set_num_threads(3)
    processor=Mask2FormerImageProcessor.from_pretrained(args.model,local_files_only=True)
    model=Mask2FormerForUniversalSegmentation.from_pretrained(args.model,local_files_only=True).eval()
    if bool(args.video) == bool(args.images):
        ap.error('provide video or --images')
    cap=cv.VideoCapture(args.video) if args.video else None
    labels=[]
    try:
        samples=[float(value) for value in args.samples.split(',')]
        if not samples: raise ValueError('At least one segmentation sample is required')
        for index,t in enumerate(samples if cap is not None else range(3)):
            if cap is not None:
                cap.set(cv.CAP_PROP_POS_MSEC,t*1000)
                ok,frame=cap.read()
            else:
                frame=cv.imdecode(np.fromfile(args.images[index], dtype=np.uint8), cv.IMREAD_COLOR)
                ok=frame is not None
            if not ok: raise RuntimeError(f'No frame at {t}')
            x,y,w,h=map(int,args.crop.split(','))
            if cap is not None:
                frame=frame[y:y+h,x:x+w]
            small=cv.resize(frame,(1280,720),interpolation=cv.INTER_AREA)
            rgb=cv.cvtColor(small,cv.COLOR_BGR2RGB)
            start=time.perf_counter()
            data=processor(images=rgb,return_tensors='pt',size={'shortest_edge':720,'longest_edge':1280})
            with torch.inference_mode():
                output=model(**data)
                result=processor.post_process_semantic_segmentation(output,target_sizes=[(540,960)])[0]
            lab=result.cpu().numpy().astype(np.uint8)
            labels.append(lab)
            print(f'Mapillary sample {t}s: {time.perf_counter()-start:.1f}s',flush=True)
            Path(args.output).parent.mkdir(parents=True,exist_ok=True)
            # Publish the first result immediately; later votes replace it atomically.
            votes=np.stack(labels)
            counts=np.stack([np.sum(votes==c,axis=0) for c in range(65)])
            semantic=counts.argmax(axis=0).astype(np.uint8)
            crossings=np.isin(semantic,[8,23]).astype(np.uint8)
            sidewalk=np.isin(semantic,[9,11,15]).astype(np.uint8)
            road=np.isin(semantic,[7,10,13,14,24]).astype(np.uint8)
            obstacles=np.isin(semantic,[2,3,4,5,6,17,30,33,34,38,39,40,42,44,45,46,47,48,49,50,51]).astype(np.uint8)
            # Remove isolated model artifacts without closing obstacles or holes.
            # Never fill a person/vehicle mask by guessing the hidden ground.
            for surface in (crossings,sidewalk):
                n,components,stats,_=cv.connectedComponentsWithStats(surface,8)
                keep=np.zeros(n,np.uint8)
                keep[1:]=(stats[1:,cv.CC_STAT_AREA]>=80).astype(np.uint8)
                surface[:]=keep[components]
            sidewalk[obstacles>0]=0
            crossings[obstacles>0]=0
            dest=Path(args.output)
            tmp=dest.with_name(dest.stem+'.tmp.npz')
            np.savez_compressed(tmp,road=road,sidewalk=sidewalk,crosswalk_candidates=crossings,
                                obstacles=obstacles,pedestrian_candidate=sidewalk|crossings,semantic=semantic)
            tmp.replace(dest)
            cv.imwrite(str(dest.with_suffix('.labels.png')),semantic)
            print('Published semantic layer', {k:int(v.sum()) for k,v in {'road':road,'sidewalk':sidewalk,'crossings':crossings}.items()},flush=True)
        dest.with_suffix('.json').write_text(json.dumps({'model':'facebook/mask2former-swin-large-mapillary-vistas-semantic',
             'revision':'4772b6bf101d91f2534c106dc524d906aeb3c68a',
             'samples_s':samples if cap is not None else None,
             'sample_images':[Path(p).name for p in args.images] if args.images else None,
             'crop_xywh':list(map(int,args.crop.split(','))) if cap is not None else None,
             'inference_size':[1280,720],
             'crosswalk_classes':[8,23],'pedestrian_classes':[8,9,11,15,23],
             'status':'automatic prediction, unverified','manual_polygons':False},indent=2))
    finally:
        if cap is not None:
            cap.release()


if __name__=='__main__':main()
