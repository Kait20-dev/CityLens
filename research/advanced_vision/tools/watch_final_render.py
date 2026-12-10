"""Show completed observations from the offline render in a live OpenCV window."""
import json
import time
from pathlib import Path

import cv2 as cv
import numpy as np

from final_extreme_render import CLIPS, ROOT, draw


def main():
    title = 'CityLens | Live Offline Render'
    cv.namedWindow(title, cv.WINDOW_NORMAL | cv.WINDOW_KEEPRATIO)
    cv.resizeWindow(title, 1440, 850)
    current_clip = None
    cap = None
    layers = None
    trails = {}
    offset = 0
    idle_since = time.monotonic()
    try:
        while True:
            advanced = False
            akihabara_progress = ROOT / 'akihabara' / 'progress.json'
            first_done = (akihabara_progress.exists() and
                          json.loads(akihabara_progress.read_text(encoding='utf-8')).get('stage') != 'analysis')
            clips = CLIPS[1:] if first_done and (ROOT/'shibuya'/'observations.jsonl').exists() else CLIPS[:1]
            for name, video, _, _ in clips:
                out = ROOT / name
                journal = out / 'observations.jsonl'
                mask = out / 'mapillary-ground.npz'
                if not journal.exists() or not mask.exists():
                    continue
                if current_clip != name:
                    if cap: cap.release()
                    cap = cv.VideoCapture(video)
                    with np.load(mask) as data:
                        layers = {key: data[key] for key in data.files}
                    current_clip, offset, trails = name, 0, {}
                with journal.open('r', encoding='utf-8') as handle:
                    handle.seek(offset)
                    while True:
                        line = handle.readline()
                        if not line or not line.endswith('\n'):
                            break
                        offset = handle.tell()
                        record = json.loads(line)
                        cap.set(cv.CAP_PROP_POS_FRAMES, record['source_frame'])
                        ok, source = cap.read()
                        if not ok: continue
                        image = draw(source, record, layers, trails, name, True)
                        cv.imshow(title, image)
                        advanced = True
                        idle_since = time.monotonic()
                        if cv.waitKey(1) & 0xff == 27:
                            return
            if not advanced:
                if cv.waitKey(100) & 0xff == 27:
                    return
                if time.monotonic() - idle_since > 300:
                    final = ROOT / 'shibuya' / 'progress.json'
                    if final.exists() and json.loads(final.read_text(encoding='utf-8')).get('stage') == 'complete':
                        return
    finally:
        if cap: cap.release()
        cv.destroyAllWindows()


if __name__ == '__main__':
    main()
