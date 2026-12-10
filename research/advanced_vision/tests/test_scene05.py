"""Synthetic line trajectories; not real-world counting accuracy."""
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from validate_scene05 import Crossings
from citylens_vision.counting import Zone, ControlLine


def test_repeated_real_crossing_is_counted_but_jitter_is_not():
    counter=Crossings();zone=Zone('z',np.array([[0,0],[100,0],[100,100],[0,100]],float))
    line=ControlLine('g',(0,50),(100,50),3)
    for i,y in enumerate([40,49,51,60,50,40,60]):
        track=SimpleNamespace(tid=1,cls=0,box=np.array([45,y-10,55,y]))
        counter.update([track],i*.1,[line],zone)
    assert [e['direction'] for e in counter.events]==['forward','backward','forward']


def test_unobserved_gap_cannot_create_a_crossing():
    counter=Crossings();zone=Zone('z',np.array([[0,0],[100,0],[100,100],[0,100]],float))
    line=ControlLine('g',(0,50),(100,50),3)
    for t,y in [(0,40),(2,60)]:
        counter.update([SimpleNamespace(tid=1,cls=0,box=np.array([45,y-10,55,y]))],t,[line],zone)
    assert not counter.events
