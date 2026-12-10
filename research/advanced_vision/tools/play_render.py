"""Play a completed CityLens render in a local OpenCV window."""
import argparse
import time

import cv2 as cv


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('video')
    args = parser.parse_args()
    cap = cv.VideoCapture(args.video)
    if not cap.isOpened():
        raise RuntimeError(f'Cannot open {args.video}')
    fps = cap.get(cv.CAP_PROP_FPS)
    title = 'CityLens | Shibuya Final Render'
    cv.namedWindow(title, cv.WINDOW_NORMAL | cv.WINDOW_KEEPRATIO)
    cv.resizeWindow(title, 1440, 850)
    paused = False
    last = None
    try:
        while True:
            start = time.monotonic()
            if not paused:
                ok, frame = cap.read()
                if not ok:
                    cap.set(cv.CAP_PROP_POS_FRAMES, 0)
                    continue
                last = frame
            if last is not None:
                cv.imshow(title, last)
            delay = max(1, round(1000/fps - (time.monotonic()-start)*1000)) if fps > 0 else 30
            key = cv.waitKey(delay if not paused else 100) & 0xff
            if key == 27 or cv.getWindowProperty(title, cv.WND_PROP_VISIBLE) < 1:
                break
            if key == 32:
                paused = not paused
    finally:
        cap.release()
        cv.destroyAllWindows()


if __name__ == '__main__':
    main()
