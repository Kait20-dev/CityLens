"""Replay identical cached detections at two inference cadences."""
import json
from pathlib import Path
import sqlite3
import sys
import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from validate_scene05 import Crossings
from citylens_vision.pipeline import load_scene
from citylens_vision.tracker import ByteTrackDt,TrackerConfig
from citylens_vision.types import Detections

root=Path('dataset.local/scene05')
with sqlite3.connect(root/'pilot5/analysis.sqlite3') as db:
    rows=[json.loads(x[0]) for x in db.execute('select record from frames order by sample')]
profile=json.loads(Path('research/advanced_vision/configs/recovery_cuda.json').read_text())
results=[]
for stride in [1,2]:
    scene=load_scene(root/'scene.json',1920,1080)
    tracker=ByteTrackDt(TrackerConfig.from_dict(profile['tracker']['params']))
    counter=Crossings();history={};gaps=jumps=0;occupancy=[]
    for record in rows[::stride]:
        d=record['detections'];t=record['source_time_s']
        detections=Detections(np.array(d['boxes'],np.float32).reshape(-1,4),np.array(d['scores'],np.float32),np.array(d['classes'],np.int32))
        tracks=tracker.update(detections,t);counter.update(tracks,t,scene['lines'],scene['zones'][0])
        occupancy.append(sum(tr.cls==0 and scene['zones'][0].contains(((tr.box[0]+tr.box[2])/2,tr.box[3])) for tr in tracks))
        for tr in tracks:
            if tr.cls!=0:continue
            foot=np.array([(tr.box[0]+tr.box[2])/2,tr.box[3]])
            if tr.tid in history:
                oldt,old=history[tr.tid]
                gaps+=int(t-oldt>stride/5+.01)
                jumps+=int(np.linalg.norm(foot-old)>max(10,(tr.box[3]-tr.box[1])*.7))
            history[tr.tid]=(t,foot)
    events={line.name:{direction:sum(e['line']==line.name and e['direction']==direction for e in counter.events) for direction in ['forward','backward']} for line in scene['lines']}
    results.append(dict(fps=5/stride,samples=len(occupancy),events=events,person_track_ids_diagnostic_only=len(history),recoveries=gaps,suspicious_jumps=jumps,mean_occupancy=float(np.mean(occupancy))))
(root/'cadence-check.json').write_text(json.dumps(results,indent=2))
print(json.dumps(results))
