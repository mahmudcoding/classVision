"""The live pipeline: newest camera frame -> faces -> tracks -> names -> live view.

It also keeps, for the attendance records, when each person was seen since the last seat
check, collects face samples while someone enrols in front of the camera, and (auto-save) offers
faces it does not know as new people, with a few pictures, so they can be named later.

The camera only runs while it is needed: during a lecture, during enrolment, and while someone
has the live view open (it switches off 15 s after the last viewer leaves).
"""

from __future__ import annotations

import queue
import threading
import time
from datetime import datetime

import cv2
import numpy as np

from .camera import Camera, describe_source
from .faces import Face, FaceEngine, face_crop
from .gallery import Gallery
from .overlay import Hud, Overlay
from .tracker import Tracker

VIEWER_GRACE_S = 15.0
NEW_PERSON_SAMPLES = 5  # face samples of an unknown track before it is offered as a new person
NEW_PERSON_SECONDS = 1.5  # ...collected over at least this long


def good_face(face: Face) -> bool:
    return face.embedding is not None and face.width >= 60 and face.score >= 0.6


def consistent(vectors: list[np.ndarray], minimum: float = 0.5) -> list[int]:
    """Indexes of the samples that agree with the others (drops someone else who slipped in)."""
    mean = np.mean(vectors, axis=0)
    mean /= np.linalg.norm(mean)
    return [i for i, v in enumerate(vectors) if float(v @ mean) >= minimum]


class Capture:
    """Face samples of one person for enrolment: the largest face, a few times per second."""

    def __init__(self, seconds: float, max_samples: int):
        self.seconds, self.max_samples = seconds, max_samples
        self.deadline: float | None = None  # starts with the first camera frame
        self.samples: list[tuple[np.ndarray, bytes | None]] = []  # (embedding, face picture)
        self.last = 0.0
        self.done = threading.Event()

    def offer(self, face: Face | None, now: float, frame: np.ndarray) -> None:
        if self.deadline is None:
            self.deadline = now + self.seconds
        if face is not None and good_face(face) and now - self.last >= 0.3:
            self.samples.append((face.embedding.copy(), face_crop(frame, face.bbox)))
            self.last = now
        if len(self.samples) >= self.max_samples or now >= self.deadline:
            self.done.set()


class LiveVision:
    def __init__(self, source: str = "0", threshold: float = 0.4, det_size: int = 640, display_width: int = 1280,
                 blur_unknown: bool = False):
        self.threshold, self.det_size, self.display_width = threshold, det_size, display_width
        self._source, self._label = source, None
        self._engine: FaceEngine | None = None
        self.engine_lock = threading.Lock()  # one model run at a time (live loop and photo enrolment)
        self.engine_error: str | None = None
        self._camera: Camera | None = None
        self._gallery = Gallery([])
        self._unnamed: set[int] = set()  # people saved automatically and not named yet (drawn in blue)
        self.auto_save = False  # offer unknown faces as new people
        self.candidates: queue.Queue = queue.Queue()  # {"samples": [(embedding, picture), ...]}
        self._tracker = Tracker()
        self._overlay = Overlay(blur_unknown=blur_unknown)
        self._title = "Camera preview"
        self._clock: tuple[datetime, datetime] | None = None  # lecture start, end
        self._flash_until = 0.0
        self._lock = threading.Lock()
        self._window: dict[int, list] = {}  # student id -> [first seen, last seen, best score] since the last collect()
        self._capture: Capture | None = None
        self._jpeg: bytes | None = None
        self._jpeg_id = 0
        self._last_demand = 0.0
        self._last_frame = 0.0
        self._hold = False
        self.stats = {"faces": 0, "recognised": 0, "fps": 0.0}
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name="live-vision")

    # ---- control ---------------------------------------------------------------------------------
    def start(self) -> "LiveVision":
        self._thread.start()
        return self

    def shutdown(self) -> None:
        self._stop.set()
        self._thread.join(timeout=3)
        if self._camera:
            self._camera.stop()

    def touch(self) -> None:
        """Someone is looking at the live view: keep the camera on a little longer."""
        self._last_demand = time.time()

    def hold(self, on: bool) -> None:
        """Keep the camera on regardless of viewers (a lecture is running)."""
        self._hold = on
        if on:
            self.touch()

    @property
    def source(self) -> str:
        return self._source

    def set_source(self, source: str, label: str | None = None) -> None:
        self._label = label
        self._source = source.strip()

    def set_gallery(self, people: list[tuple[int, str, list[np.ndarray]]], unnamed: set[int] | None = None) -> None:
        self._gallery = Gallery(people)
        self._unnamed = set(unnamed or ())

    def set_lecture(self, title: str | None, start: datetime | None = None, end: datetime | None = None) -> None:
        self._title = title or "Camera preview"
        self._clock = (start, end) if start and end else None

    def flash(self) -> None:
        self._flash_until = time.time() + 0.8

    def status(self) -> dict:
        cam = self._camera
        return {
            "source": self._source,
            "source_label": self._label or describe_source(self._source),
            "running": bool(cam and cam.opened),
            "error": self.engine_error or (cam.error if cam else None),
            "size": list(cam.size) if cam and cam.size else None,
            "camera_fps": round(cam.fps, 1) if cam else 0.0,
            **self.stats,
            "fps": round(self.stats["fps"], 1),
            "gallery": len(self._gallery),
        }

    # ---- attendance --------------------------------------------------------------------------------
    def collect(self) -> dict[int, tuple[datetime, datetime, float]]:
        """People recognised since the last call: id -> (first seen, last seen, best score)."""
        with self._lock:
            window, self._window = self._window, {}
        return {sid: (v[0], v[1], v[2]) for sid, v in window.items()}

    # ---- enrolment ------------------------------------------------------------------------------------
    def engine(self) -> FaceEngine:
        if self._engine is None:
            self._engine = FaceEngine(det_size=self.det_size)
        return self._engine

    def capture(self, seconds: float = 3.0, max_samples: int = 8) -> list[tuple[np.ndarray, bytes | None]]:
        """(embedding, face picture) samples of the person in front of the camera (largest face)."""
        cap = Capture(seconds, max_samples)
        self._capture = cap
        self.touch()
        cap.done.wait(seconds + 10)  # the camera may need a few seconds to start
        self._capture = None
        samples = cap.samples
        if len(samples) >= 2:  # drop samples of somebody else who briefly had the largest face
            samples = [samples[i] for i in consistent([v for v, _ in samples])]
        return samples

    def photo_face(self, img: np.ndarray) -> Face | None:
        with self.engine_lock:
            return self.engine().from_photo(img)

    def latest_jpeg(self) -> tuple[int, bytes | None]:
        return self._jpeg_id, self._jpeg

    # ---- loop -----------------------------------------------------------------------------------------
    def _wanted(self) -> bool:
        return self._hold or self._capture is not None or time.time() - self._last_demand < VIEWER_GRACE_S

    def _run(self) -> None:
        try:
            with self.engine_lock:
                self.engine()
        except Exception as exc:  # models missing or broken
            self.engine_error = f"Face models could not be loaded: {exc}"
        last_seq = 0
        while not self._stop.is_set():
            if not self._wanted():
                if self._camera:
                    self._camera.stop()
                    self._camera, self._tracker = None, Tracker()
                time.sleep(0.2)
                continue
            if self._camera is None or self._camera.source != self._source:
                if self._camera:
                    self._camera.stop()
                self._camera, self._tracker, last_seq = Camera(self._source, label=self._label).start(), Tracker(), 0
            got = self._camera.next_frame(last_seq, timeout=0.5)
            if got is None:
                self._publish_message(self.engine_error or self._camera.error or f"Starting {self._label or describe_source(self._source)}...")
                continue
            last_seq, frame = got
            if self.engine_error:
                self._publish_message(self.engine_error, frame)
                continue
            self._process(frame)

    def _process(self, frame: np.ndarray) -> None:
        started = time.time()
        gallery, capture = self._gallery, self._capture
        with self.engine_lock:
            engine = self.engine()
            tracks = self._tracker.update(engine.detect(frame))
            visible = [t for t in tracks if t.misses == 0]
            largest = max(visible, key=lambda t: t.face.area, default=None)
            todo = [t for t in visible if t.needs_recognition(started)]
            if capture and largest is not None and largest not in todo:
                todo.append(largest)
            engine.embed(frame, [t.face for t in todo])
        todo = [t for t in todo if t.face.embedding is not None]
        if todo:
            matches = gallery.match(np.stack([t.face.embedding for t in todo]), self.threshold)
            for t, m in zip(todo, matches):
                t.add_vote(m.student_id, m.score, started)
        for t in visible:
            if t.student_id is not None and t.student_id not in gallery.names:  # no longer on the list
                t.student_id, t.score = None, 0.0
                t.votes.clear()
        self._tracker.resolve_duplicates()
        if self.auto_save:
            self._collect_new_faces(frame, todo, started)

        stamp = datetime.now()
        with self._lock:
            for t in visible:
                if t.student_id is not None:
                    seen = self._window.get(t.student_id)
                    if seen is None:
                        self._window[t.student_id] = [stamp, stamp, t.score]
                    else:
                        seen[1], seen[2] = stamp, max(seen[2], t.score)
        if capture:
            capture.offer(largest.face if largest else None, started, frame)

        scale = min(1.0, self.display_width / frame.shape[1])
        view = cv2.resize(frame, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else frame
        faces = [(t.bbox * scale, gallery.names.get(t.student_id) if t.student_id is not None else None,
                  t.student_id in self._unnamed) for t in visible]
        recognised = sum(1 for _, name, _ in faces if name)
        fps = 1 / max(started - self._last_frame, 1e-3) if self._last_frame else 0.0
        self._last_frame = started
        self.stats = {"faces": len(visible), "recognised": recognised,
                      "fps": 0.9 * self.stats["fps"] + 0.1 * fps if self.stats["fps"] else fps}
        hud = Hud(title=self._title, live_elapsed=self._elapsed(), checking=time.time() < self._flash_until,
                  faces=len(visible), recognised=recognised, fps=self.stats["fps"])
        enrolling = largest.bbox * scale if capture and largest is not None else None
        self._publish(self._overlay.draw(view, faces, hud, enrolling=enrolling))

    def _collect_new_faces(self, frame: np.ndarray, recognised_now: list, now: float) -> None:
        """Unknown faces seen clearly for a moment are offered (once per track) as a new person."""
        for t in recognised_now:
            if t.student_id is not None or t.submitted or not good_face(t.face):
                continue
            if any(v is not None for v, _ in list(t.votes)[-3:]):  # recently matched someone: not new
                continue
            if now - t.last_sample >= 0.3:
                t.samples.append((t.face.embedding.copy(), face_crop(frame, t.face.bbox)))
                t.last_sample = now
            if len(t.samples) >= NEW_PERSON_SAMPLES and now - t.born >= NEW_PERSON_SECONDS:
                keep = consistent([v for v, _ in t.samples])
                if len(keep) >= NEW_PERSON_SAMPLES - 1:
                    self.candidates.put({"samples": [t.samples[i] for i in keep][:8]})
                    t.submitted = True
                else:  # mixed faces (tracking swapped people): start again
                    t.samples.clear()

    def _elapsed(self) -> str | None:
        if not self._clock:
            return None
        start, end = self._clock
        fmt = lambda s: f"{int(s) // 60:02d}:{int(s) % 60:02d}"  # noqa: E731
        return f"{fmt(max(0.0, (datetime.now() - start).total_seconds()))} / {fmt((end - start).total_seconds())}"

    def _publish(self, view: np.ndarray) -> None:
        ok, jpeg = cv2.imencode(".jpg", view, [cv2.IMWRITE_JPEG_QUALITY, 80])
        if ok:
            self._jpeg, self._jpeg_id = jpeg.tobytes(), self._jpeg_id + 1

    def _publish_message(self, message: str, frame: np.ndarray | None = None) -> None:
        if frame is None:
            view = np.full((720, 1280, 3), 24, dtype=np.uint8)
        else:
            scale = min(1.0, self.display_width / frame.shape[1])
            view = (cv2.resize(frame, None, fx=scale, fy=scale) * 0.3).astype(np.uint8)
        parts = message.split(". ", 1)  # long hints go on the second line
        view = self._overlay.draw(view, [], Hud(title=self._title, message=parts[0]))
        if len(parts) > 1:
            view = _caption(view, parts[1])
        self._publish(view)
        time.sleep(0.3)


def _caption(view: np.ndarray, text: str) -> np.ndarray:
    from PIL import Image, ImageDraw

    from .overlay import font

    pil = Image.fromarray(cv2.cvtColor(view, cv2.COLOR_BGR2RGB))
    d = ImageDraw.Draw(pil)
    f = font(18)
    words, lines, line = text.split(), [], ""
    for word in words:
        if d.textlength(f"{line} {word}", font=f) > view.shape[1] - 160:
            lines.append(line)
            line = word
        else:
            line = f"{line} {word}".strip()
    lines.append(line)
    y = view.shape[0] / 2 + 30
    for ln in lines:
        d.text(((view.shape[1] - d.textlength(ln, font=f)) / 2, y), ln, font=f, fill=(200, 204, 212))
        y += 26
    return cv2.cvtColor(np.asarray(pil), cv2.COLOR_RGB2BGR)
