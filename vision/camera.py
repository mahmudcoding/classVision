"""Reading frames from a camera in the background, always keeping only the newest one.

Sources:
  "0", "1", ...               a camera by number (on a Mac: built-in camera, iPhone via Continuity Camera)
  rtsp://... / http://...     a network camera or a phone camera app's stream
  path/to/video.mp4           a recording, played in a loop at normal speed (for testing)
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import threading
import time
import urllib.request
from pathlib import Path

import cv2
import numpy as np


def request_camera_access(source: str, log=print, wait_s: float | None = None) -> bool:
    """macOS asks the user for camera access only when the request comes from the main thread,
    so do it once at startup, before the camera threads start. Returns True if access is granted.

    The permission belongs to the app the server was started from (Terminal, or ClassVision.app,
    which asks by itself and sets CLASSVISION_CAMERA_WAIT=0).
    """
    if sys.platform != "darwin" or not source.strip().isdigit():
        return True
    if wait_s is None:
        wait_s = float(os.environ.get("CLASSVISION_CAMERA_WAIT", "45"))
    deadline, asked = time.time() + wait_s, False
    while True:
        cap = cv2.VideoCapture(0, cv2.CAP_AVFOUNDATION)  # any camera will do; on the main thread it shows the prompt
        ok = cap.isOpened()
        cap.release()
        if ok:
            if asked:
                log("Camera access granted.")
            break
        if time.time() > deadline:
            log("No camera access yet. Allow it in System Settings > Privacy & Security > Camera for the app you started "
                "ClassVision from, then restart it. (Camera number wrong? Change it on the Camera page.)")
            break
        if not asked:
            log("Waiting for camera access: click Allow on the macOS prompt...")
            asked = True
        time.sleep(1.0)
    os.environ["OPENCV_AVFOUNDATION_SKIP_AUTH"] = "1"  # camera threads must not ask again (they cannot)
    return ok


def describe_source(source: str) -> str:
    source = source.strip()
    if source.isdigit():
        return f"camera {source}"
    return source if "://" in source else Path(source).name


def is_http(source: str) -> bool:
    return source.strip().lower().startswith(("http://", "https://"))


class Camera:
    def __init__(self, source: str, width: int = 1920, height: int = 1080, label: str | None = None):
        self.source = source.strip()
        self.label = label
        self.width, self.height = width, height
        self.error: str | None = None
        self.opened = False
        self.fps = 0.0
        self.size: tuple[int, int] | None = None
        self._frame: np.ndarray | None = None
        self._jpeg: bytes | None = None  # MJPEG sources: frames stay compressed until someone needs one
        self._seq = 0
        self._frame_seq = 0  # the frame number self._frame belongs to
        self._cond = threading.Condition()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name=f"camera-{self.source}")

    def start(self) -> "Camera":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=3)

    def next_frame(self, after: int, timeout: float) -> tuple[int, np.ndarray] | None:
        """The newest frame if it is newer than `after`, waiting up to `timeout` seconds for one."""
        with self._cond:
            if self._seq <= after:
                self._cond.wait(timeout)
            if self._seq <= after:
                return None
            seq, frame, jpeg = self._seq, self._frame, self._jpeg
        if self._frame_seq != seq:  # decode only the frames that are actually used
            if jpeg is None:
                return None
            frame = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
            if frame is None:
                return None
            self.size = (frame.shape[1], frame.shape[0])
            with self._cond:
                if self._seq == seq:
                    self._frame, self._frame_seq = frame, seq
        return seq, frame

    def _open(self) -> tuple[cv2.VideoCapture, bool]:
        if self.source.isdigit():
            backend = cv2.CAP_AVFOUNDATION if sys.platform == "darwin" else cv2.CAP_ANY
            cap = cv2.VideoCapture(int(self.source), backend)
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
            return cap, False
        path = Path(self.source).expanduser()
        if path.exists():
            return cv2.VideoCapture(str(path)), True
        return cv2.VideoCapture(self.source), False

    def _not_available(self) -> str:
        if self.source.isdigit():
            hint = (" Allow camera access for the app that started ClassVision (System Settings > Privacy & Security"
                    " > Camera), and check the camera number in Settings." if sys.platform == "darwin" else "")
            return f"Camera {self.source} is not available.{hint}"
        return f"Cannot open {self.label or describe_source(self.source)}."

    def _publish(self, last: float, frame: np.ndarray | None = None, jpeg: bytes | None = None) -> float:
        now = time.time()
        self.fps = 0.9 * self.fps + 0.1 / max(now - last, 1e-3) if self.fps else 1 / max(now - last, 1e-3)
        with self._cond:
            self._seq += 1
            if frame is not None:
                self.size = (frame.shape[1], frame.shape[0])
                self._frame, self._frame_seq, self._jpeg = frame, self._seq, None
            else:
                self._jpeg = jpeg
            self._cond.notify_all()
        return now

    def _run_mjpeg(self) -> None:
        """MJPEG over HTTP (multipart JPEG frames): ClassVision.app's cameras, phone camera apps, IP cameras."""
        while not self._stop.is_set():
            try:
                req = urllib.request.Request(self.source, headers={"User-Agent": "ClassVision"})
                with urllib.request.urlopen(req, timeout=6) as resp:
                    self.error, buf, last = None, bytearray(), time.time()
                    while not self._stop.is_set():
                        chunk = resp.read1(1 << 16)
                        if not chunk:
                            raise ConnectionError("stream ended")
                        buf += chunk
                        while True:  # a JPEG runs from FF D8 to FF D9
                            start = buf.find(b"\xff\xd8")
                            end = buf.find(b"\xff\xd9", start + 2) if start >= 0 else -1
                            if start < 0:
                                del buf[:-1]
                                break
                            if end < 0:
                                del buf[:start]
                                break
                            jpeg = bytes(buf[start:end + 2])
                            del buf[:end + 2]
                            self.opened = True
                            last = self._publish(last, jpeg=jpeg)
            except urllib.error.HTTPError as exc:  # the camera service explains what is wrong
                detail = exc.read().decode(errors="ignore").strip()
                self.error = detail or f"{self.label or describe_source(self.source)} answered HTTP {exc.code}. Retrying..."
            except TimeoutError:
                name = self.label or describe_source(self.source)
                self.error = (f"No pictures from {name}. Keep the iPhone locked, still and in landscape near the Mac, or connect "
                              "the cable." if "iphone" in name.lower() else f"No pictures from {name}. Retrying...")
            except Exception as exc:  # unreachable, camera gone, stream ended: retry
                self.error = f"Cannot get pictures from {self.label or describe_source(self.source)} ({exc.__class__.__name__}). Retrying..."
            self.opened = False
            self._stop.wait(2.0)

    def _run(self) -> None:
        if is_http(self.source):
            return self._run_mjpeg()
        while not self._stop.is_set():
            cap, is_file = self._open()
            if not cap.isOpened():
                self.error, self.opened = self._not_available(), False
                cap.release()
                self._stop.wait(2.0)
                continue
            file_fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
            self.error, self.opened, failures = None, True, 0
            last = time.time()
            while not self._stop.is_set():
                ok, frame = cap.read()
                if not ok:
                    if is_file:  # loop recordings
                        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                        continue
                    failures += 1
                    if failures > 50:  # the camera went away: reopen it
                        self.error = f"Lost {describe_source(self.source)}; reconnecting..."
                        break
                    time.sleep(0.02)
                    continue
                failures = 0
                now = last = self._publish(last, frame=frame)
                if is_file:
                    time.sleep(max(0.0, 1 / file_fps - (time.time() - now)))
            cap.release()
            self.opened = False


def probe_cameras(max_index: int = 5, skip: set[int] | None = None) -> list[dict]:
    """Try camera numbers 0..max_index-1; for each one that works, its size and a small snapshot (JPEG bytes)."""
    found = []
    for index in range(max_index):
        if skip and index in skip:
            continue
        cam = Camera(str(index)).start()
        got, deadline = None, time.time() + 4
        while got is None and time.time() < deadline and not (cam.error and time.time() > deadline - 2):
            got = cam.next_frame(0, 0.25)
        cam.stop()
        if got is None:
            continue
        frame = got[1]
        thumb = cv2.resize(frame, (320, round(320 * frame.shape[0] / frame.shape[1])), interpolation=cv2.INTER_AREA)
        ok, jpeg = cv2.imencode(".jpg", thumb, [cv2.IMWRITE_JPEG_QUALITY, 80])
        found.append({"index": index, "width": frame.shape[1], "height": frame.shape[0], "snapshot": jpeg.tobytes() if ok else b""})
    return found


def bridge_cameras(bridge: str, timeout: float = 8.0) -> list[dict]:
    """Cameras served by ClassVision.app (iPhone via Continuity Camera included), each with a snapshot."""
    with urllib.request.urlopen(f"{bridge}/cameras", timeout=3) as resp:
        devices = json.loads(resp.read())
    found = []
    for dev in devices:
        cam_id = "iphone" if dev["kind"] == "iPhone" else urllib.parse.quote(dev["id"], safe="")  # follows the phone if re-added
        snapshot = b""
        try:
            with urllib.request.urlopen(f"{bridge}/camera/{cam_id}/snapshot.jpg", timeout=timeout) as resp:
                snapshot = resp.read()
        except OSError:
            pass  # listed but not delivering pictures (e.g. the phone is busy): still offer it
        found.append({"source": f"{bridge}/camera/{cam_id}.mjpg", "name": dev["name"], "kind": dev["kind"], "snapshot": snapshot})
    return found
