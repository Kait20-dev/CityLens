"""Append verified calibration results to completed video; no new inference."""
import json
from pathlib import Path
import sqlite3
import cv2 as cv
import imageio_ffmpeg
import numpy as np


def main():
    root=Path('dataset.local/scene05/full');summary=json.loads((root/'summary.json').read_text())
    with sqlite3.connect(root/'analysis.sqlite3') as db:records=[json.loads(x[0]) for x in db.execute('select record from frames order by sample')]
    valid=summary['metric_calibration']=='valid';grid=np.zeros((1080,1920),np.uint8)
    if valid:
        calibration=json.loads((root/'calibration/calibration.json').read_text());H=np.array(calibration['homography_image_to_ground'])
        mask=cv.imread(str(root/'usable-mask.png'),0);ys,xs=np.where(mask>0)
        points=np.column_stack([xs[::20],ys[::20]]).astype(np.float64)
        ground=cv.perspectiveTransform(points[None],H)[0]
        if not np.isfinite(ground).all():raise RuntimeError('Nonfinite ground projection')
        lo=np.floor(ground.min(0));hi=np.ceil(ground.max(0))
        if np.max(hi-lo)>300:raise RuntimeError('Grid extent implausible; calibration withheld')
        back=np.linalg.inv(H)
        for axis in (0,1):
            for v in np.arange(lo[axis],hi[axis]+.1):
                a,b=lo.copy(),hi.copy();a[axis]=v;b[axis]=v
                px=cv.perspectiveTransform(np.array([[a,b]],np.float64),back)[0]
                if np.isfinite(px).all() and np.abs(px).max()<1e7:cv.line(grid,tuple(np.rint(px[0]).astype(int)),tuple(np.rint(px[1]).astype(int)),255,1,cv.LINE_AA)
        grid[mask==0]=0
        # Mask-only top view preserves predicted obstacles and holes, with 1 m grid.
        scale=min(700/max(hi[0]-lo[0],1),850/max(hi[1]-lo[1],1))
        to_px=np.array([[scale,0,30-lo[0]*scale],[0,-scale,30+hi[1]*scale],[0,0,1.]])
        size=(round((hi[0]-lo[0])*scale)+60,round((hi[1]-lo[1])*scale)+60)
        top=cv.warpPerspective(mask,to_px@H,size,flags=cv.INTER_NEAREST)
        top=cv.cvtColor(top,cv.COLOR_GRAY2BGR);top[top[:,:,0]>0]=(70,170,80)
        for axis in (0,1):
            for v in np.arange(lo[axis],hi[axis]+.1):
                a,b=lo.copy(),hi.copy();a[axis]=v;b[axis]=v
                px=cv.perspectiveTransform(np.array([[a,b]],np.float64),to_px)[0]
                cv.line(top,tuple(np.rint(px[0]).astype(int)),tuple(np.rint(px[1]).astype(int)),(100,100,100),1)
        cv.putText(top,'1 x 1 m | prior-based calibration',(8,20),cv.FONT_HERSHEY_SIMPLEX,.4,(255,255,255),1)
        cv.imwrite(str(root/'calibration/birdseye-mask-grid-1m.png'),top)
        cv.imwrite(str(root/'calibration/image-grid-1m.png'),grid)
    cap=cv.VideoCapture(str(root/'processed.mp4'));writer=None;count=0
    try:
        writer=imageio_ffmpeg.write_frames(str(root/'processed-final.mp4'),(1920,1080),fps=summary['inference_fps'],codec='libx264',pix_fmt_in='bgr24',pix_fmt_out='yuv420p',macro_block_size=2,output_params=['-preset','veryfast','-crf','21']);writer.send(None)
        for r in records:
            ok,frame=cap.read()
            if not ok:raise RuntimeError('Early video EOF during metrics render')
            if valid:
                frame[grid>0]=(frame[grid>0]*.45+np.array([230,230,230])*.55).astype(np.uint8)
            cv.rectangle(frame,(0,0),(1920,108),(24,25,30),-1)
            rows=[f"CityLens | Scene 05 | YOLOX-X CUDA FP32 + ByteTrackDt | source {r['source_time_s']:.2f}s / 900s",
                  f"Cadence 5 Hz | current zone occupancy: {r['occupancy']} | image issues: {', '.join(r['image_issues']) or 'none'} (not detector accuracy)"]
            if valid:
                d=summary['dimensions'];ranges=summary['metric_ranges'];area=d['area_m2']
                density=r['occupancy']/area if r['occupancy'] is not None else None
                rows += [f"PRIOR-BASED METRIC ESTIMATE | L={d['length_m']:.2f}m W={d['width_m']:.2f}m A={area:.2f}m2 | 1m grid",
                         f"Area sensitivity range {ranges['area_m2'][0]:.2f}-{ranges['area_m2'][1]:.2f}m2 | current density {density if density is not None else 'unavailable'} people/m2"]
            else:rows += [f"Metric calibration: {summary['metric_calibration']} | no metre grid or metric density",
                          'Visible section is clipped at the lower image edge; no reference dimensions used for fitting.']
            for i,text in enumerate(rows):cv.putText(frame,text,(12,23+i*25),cv.FONT_HERSHEY_SIMPLEX,.55,(235,235,235),1,cv.LINE_AA)
            writer.send(frame);count+=1
    finally:
        cap.release()
        if writer:writer.close()
    if count!=summary['sample_count']:raise RuntimeError('Metrics video frame mismatch')
    (root/'processed-final.mp4').replace(root/'processed.mp4')
    print('Final metric overlay rendered',count)


if __name__=='__main__':main()
