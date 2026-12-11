"""Display the native worker preview through a local or SSH-forwarded HTTP endpoint."""

import argparse
import time
from urllib.request import urlopen

import cv2
import numpy as np


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('preview')
    args = parser.parse_args()
    title = 'CityLens LIVE | Native CUDA preview'
    cv2.namedWindow(title, cv2.WINDOW_NORMAL)
    cv2.resizeWindow(title, 1440, 810)
    last = None
    try:
        while True:
            try:
                with urlopen(args.preview, timeout=.5) as response:
                    encoded = response.read()
                if encoded != last:
                    frame = cv2.imdecode(np.frombuffer(encoded, np.uint8), cv2.IMREAD_COLOR)
                    if frame is not None:
                        cv2.imshow(title, frame)
                        last = encoded
            except OSError:
                waiting = np.zeros((360, 640, 3), np.uint8)
                cv2.putText(waiting, 'Waiting for native LIVE', (30, 180),
                            cv2.FONT_HERSHEY_SIMPLEX, .8, (240,240,240), 2)
                cv2.imshow(title, waiting)
            if cv2.waitKey(25) & 255 == 27 or cv2.getWindowProperty(title, cv2.WND_PROP_VISIBLE) < 1:
                return
            time.sleep(.075)
    finally:
        cv2.destroyAllWindows()


if __name__ == '__main__':
    main()
