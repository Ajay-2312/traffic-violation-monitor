import logging
import time
from pathlib import Path
from threading import Condition, Event, RLock, Thread

import cv2

from src.signal import is_light_red, snap_signal
from src.violation import ViolationChecker


LOG = logging.getLogger(__name__)
FRAME_SIZE = (1280, 720)
DEFAULT_LINE = {"p1": {"x": 0.1, "y": 0.5}, "p2": {"x": 0.9, "y": 0.5},
                "direction": "bottom-to-top"}


def jpeg(frame):
    ok, buffer = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 78])
    if not ok:
        raise RuntimeError("Could not encode video frame")
    return buffer.tobytes()


def signal_box(frame, bounds):
    h, w = frame.shape[:2]
    return [int(bounds[key] * size) for key, size in zip(("x1", "y1", "x2", "y2"), (w, h, w, h))]


class Monitor:
    def __init__(self, run_id, kind, source, path, preview, store, model_path):
        self.id = run_id
        self.kind = kind
        self.source = source
        self.path = path
        self.model_path = model_path
        self.store = store
        self.lock = RLock()
        self.status = "ready"
        self.error = None
        self.line = DEFAULT_LINE.copy()
        self.roi = None
        self.speed = None
        self.zone = None
        self.tight_roi = None
        self.frame = jpeg(preview) if preview is not None else None
        self.frame_number = int(self.frame is not None)
        self.checker = None
        self.engine = None
        self.started_at = None
        self.red_since = None
        self.frames_processed = 0
        self.fps = 10 if kind == "webcam" else 30

    def state(self):
        return {"id": self.id, "kind": self.kind, "source": self.source, "status": self.status,
                "error": self.error, "frame_number": self.frame_number, "line": self.line, "roi": self.roi,
                "speed": self.speed, "zone": self.zone}

    def set_status(self, status):
        self.store.set_status(self.id, status)
        self.status = status

    def start(self):
        self.checker = ViolationChecker(self.line, self.speed, self.zone)
        self.started_at = time.monotonic()
        self.set_status("running")
        if self.kind != "webcam":
            Thread(target=self._process_video, name=f"monitor-{self.id[:8]}", daemon=True).start()

    def stop(self):
        with self.lock:
            if self.status in ("ready", "running"):
                self.set_status("stopped")
            self.engine = None

    def _failure(self):
        LOG.exception("Processing failed for run %s", self.id)
        self.error = "Video processing failed. Check the backend logs."
        self.status = "failed"
        self.engine = None
        try:
            self.store.set_status(self.id, "failed")
        except Exception:
            LOG.exception("Could not save failed state for run %s", self.id)

    def _process_video(self):
        capture = None
        try:
            if self.kind == "rtsp":
                self._process_live()
                return
            capture = open_capture(self.path)
            if not capture.isOpened():
                raise RuntimeError("Could not open the selected source")

            fps = capture.get(cv2.CAP_PROP_FPS)
            self.fps = fps if 0 < fps <= 240 else 30
            last_seconds = -1
            while self.status == "running":
                ok, frame = capture.read()
                with self.lock:
                    if self.status != "running":
                        break
                    if not ok:
                        if self.frames_processed == 0:
                            raise RuntimeError("The video source stopped delivering frames")
                        self.set_status("completed")
                        self.engine = None
                        break
                    seconds = capture.get(cv2.CAP_PROP_POS_MSEC) / 1000
                    if not seconds > last_seconds:
                        seconds = max(0, last_seconds + 1 / self.fps)
                    self.process(frame, seconds)
                    last_seconds = seconds
        except Exception:
            with self.lock:
                if self.status == "running":
                    self._failure()
        finally:
            if capture is not None:
                capture.release()
            if self.kind == "upload":
                Path(self.path).unlink(missing_ok=True)

    def _process_live(self):
        self.fps = 10
        stream = LiveCapture(self.path)
        number = 0
        try:
            while self.status == "running":
                number, received, frame = stream.latest(number)
                with self.lock:
                    if self.status == "running":
                        self.process(frame, received - self.started_at)
        finally:
            stream.stop.set()

    def webcam_frame(self, frame):
        with self.lock:
            if self.status == "ready":
                frame = cv2.resize(frame, FRAME_SIZE)
                self.publish(frame)
                return self.frame
            if self.status != "running":
                return None
            try:
                self.process(frame, time.monotonic() - self.started_at)
            except Exception:
                self._failure()
                raise
            return self.frame

    def publish(self, frame):
        self.frame = jpeg(frame)
        self.frame_number += 1

    def process(self, frame, seconds):
        if self.engine is None:
            from src.detector import Detector

            if not self.model_path.is_file():
                raise FileNotFoundError("Set MODEL_PATH to the OpenCV Zoo YOLOX model")
            self.engine = Detector(self.model_path, self.fps)
        frame = cv2.resize(frame, FRAME_SIZE)
        width, height = FRAME_SIZE
        if self.frames_processed % 90 == 0:
            self.tight_roi = snap_signal(frame, self.roi, self.engine)
        x1, y1, x2, y2 = signal_box(frame, self.tight_roi)
        red = is_light_red(frame, (x1, y1, x2, y2))
        if not red:
            self.red_since = None
        elif self.red_since is None:
            self.red_since = seconds
        armed = self.red_since is not None and seconds - self.red_since >= 0.10

        tracks = self.engine.track(frame)
        cv2.rectangle(frame, (x1, y1), (x2, y2), (255, 255, 0), 2)
        draw_line(frame, self.line, (235, 180, 30))
        if self.speed:
            draw_line(frame, self.speed["entry"], (180, 130, 255))
            draw_line(frame, self.speed["exit"], (180, 130, 255))
        if self.zone:
            zx1, zy1, zx2, zy2 = signal_box(frame, self.zone)
            cv2.rectangle(frame, (zx1, zy1), (zx2, zy2), (240, 130, 240), 2)
        events = []
        for track_id, (left, top, right, bottom) in tracks:
            point = ((left + right) / (2 * width), bottom / height)
            events.extend(self.checker.check(track_id, point, seconds, armed))
            color = (0, 0, 255) if track_id in self.checker.violated_ids else (30, 230, 100)
            cv2.rectangle(frame, (left, top), (right, bottom), color, 2)
            cv2.putText(frame, f"ID {track_id}", (left, max(top - 6, 14)), 0, 0.65, color, 2)
        cv2.putText(frame, "Red signal" if armed else "Red signal not confirmed",
                    (22, 36), 0, 0.8, (30, 30, 255) if armed else (230, 230, 230), 2)
        self.publish(frame)
        if events:
            evidence = jpeg(cv2.resize(frame, (640, 360)))
            self.store.record(self.id, events, evidence)
        self.frames_processed += 1
        if self.frames_processed % 120 == 0:
            self.checker.prune(seconds)


def draw_line(frame, line, color):
    start, end = line["p1"], line["p2"]
    width, height = FRAME_SIZE
    cv2.line(frame, (int(start["x"] * width), int(start["y"] * height)),
             (int(end["x"] * width), int(end["y"] * height)), color, 2)


class LiveCapture:
    def __init__(self, path):
        self.path = path
        self.condition = Condition()
        self.stop = Event()
        self.finished = False
        self.frame = (0, 0, None)
        Thread(target=self._read, daemon=True).start()

    def _read(self):
        capture = None
        try:
            capture = open_capture(self.path, live=True)
            while not self.stop.is_set():
                ok, frame = capture.read()
                if not ok:
                    break
                with self.condition:
                    self.frame = (self.frame[0] + 1, time.monotonic(), frame)
                    self.condition.notify()
        finally:
            if capture is not None:
                capture.release()
            with self.condition:
                self.finished = True
                self.condition.notify()

    def latest(self, number):
        with self.condition:
            self.condition.wait_for(lambda: self.frame[0] != number or self.finished, timeout=10)
            if self.frame[0] == number:
                raise RuntimeError("The IP camera stopped delivering frames")
            return self.frame


def open_capture(path, live=False):
    if live:
        return cv2.VideoCapture(
            str(path), cv2.CAP_FFMPEG,
            [cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 5000, cv2.CAP_PROP_READ_TIMEOUT_MSEC, 5000],
        )
    return cv2.VideoCapture(str(path))


def preview_frame(path, live=False):
    capture = open_capture(path, live=live)
    try:
        ok, frame = capture.read()
        return cv2.resize(frame, FRAME_SIZE) if ok else None
    finally:
        capture.release()
