"""Face detection (SCRFD) and face embeddings (ArcFace) on ONNX Runtime.

A face goes through three steps:
  1. detect   - SCRFD finds the face box and 5 landmarks (eyes, nose, mouth corners);
  2. align    - the landmarks are mapped onto a fixed 112x112 template, so every face is upright
                and the same size;
  3. embed    - ArcFace turns the aligned face into a 512-number vector. Two photos of the same
                person give vectors pointing the same way (cosine similarity close to 1).

On Apple Silicon the models run on the GPU through CoreML (same results as the CPU, ~5x faster).
Set CLASSVISION_PROVIDER=cpu to force the CPU.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

import cv2
import numpy as np
import onnxruntime as ort

from .models import ensure_models

# Where the 5 landmarks of an aligned 112x112 face should be (the ArcFace training template).
ARCFACE_TEMPLATE = np.array(
    [[38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366], [41.5493, 92.3655], [70.7299, 92.2041]],
    dtype=np.float32,
)


@dataclass
class Face:
    bbox: np.ndarray  # x1, y1, x2, y2 in frame pixels
    score: float  # detector confidence 0..1
    kps: np.ndarray  # 5 x 2 landmarks
    embedding: np.ndarray | None = field(default=None, repr=False)  # unit-length 512-d vector
    picture: bytes | None = field(default=None, repr=False)  # small JPEG of the face (enrolment photos)

    @property
    def width(self) -> float:
        return float(self.bbox[2] - self.bbox[0])

    @property
    def area(self) -> float:
        return float((self.bbox[2] - self.bbox[0]) * (self.bbox[3] - self.bbox[1]))


def face_crop(frame: np.ndarray, bbox: np.ndarray, size: int = 192) -> bytes | None:
    """A small JPEG of the face with some margin, for naming people later."""
    x1, y1, x2, y2 = bbox
    w, h = x2 - x1, y2 - y1
    X1, Y1 = int(max(0, x1 - 0.35 * w)), int(max(0, y1 - 0.35 * h))
    X2, Y2 = int(min(frame.shape[1], x2 + 0.35 * w)), int(min(frame.shape[0], y2 + 0.35 * h))
    crop = frame[Y1:Y2, X1:X2]
    if crop.size == 0:
        return None
    scale = size / max(crop.shape[:2])
    if scale < 1:
        crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    ok, jpeg = cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return jpeg.tobytes() if ok else None


def providers() -> list:
    if os.environ.get("CLASSVISION_PROVIDER", "").lower() != "cpu" and "CoreMLExecutionProvider" in ort.get_available_providers():
        return [("CoreMLExecutionProvider", {"ModelFormat": "MLProgram", "MLComputeUnits": "CPUAndGPU"}), "CPUExecutionProvider"]
    return ["CPUExecutionProvider"]


def _session(path) -> ort.InferenceSession:
    options = ort.SessionOptions()
    options.log_severity_level = 3  # errors only
    return ort.InferenceSession(str(path), sess_options=options, providers=providers())


def nms(boxes: np.ndarray, scores: np.ndarray, iou_threshold: float) -> list[int]:
    """Non-maximum suppression: of boxes that overlap a lot, keep the most confident one."""
    x1, y1, x2, y2 = boxes.T
    areas = (x2 - x1) * (y2 - y1)
    order = scores.argsort()[::-1]
    keep: list[int] = []
    while order.size:
        i = int(order[0])
        keep.append(i)
        xx1, yy1 = np.maximum(x1[i], x1[order[1:]]), np.maximum(y1[i], y1[order[1:]])
        xx2, yy2 = np.minimum(x2[i], x2[order[1:]]), np.minimum(y2[i], y2[order[1:]])
        inter = np.clip(xx2 - xx1, 0, None) * np.clip(yy2 - yy1, 0, None)
        iou = inter / (areas[i] + areas[order[1:]] - inter + 1e-9)
        order = order[1:][iou <= iou_threshold]
    return keep


def similarity_transform(src: np.ndarray, dst: np.ndarray) -> np.ndarray:
    """2x3 matrix (rotation + uniform scale + shift) that best maps src points onto dst (Umeyama)."""
    n = src.shape[0]
    src_mean, dst_mean = src.mean(0), dst.mean(0)
    src_c, dst_c = src - src_mean, dst - dst_mean
    cov = dst_c.T @ src_c / n
    u, s, vt = np.linalg.svd(cov)
    d = np.ones(2)
    if np.linalg.det(u) * np.linalg.det(vt) < 0:
        d[-1] = -1
    rot = u @ np.diag(d) @ vt
    scale = (s * d).sum() / (src_c.var(0).sum())
    m = np.zeros((2, 3), dtype=np.float32)
    m[:, :2] = scale * rot
    m[:, 2] = dst_mean - scale * rot @ src_mean
    return m


def align_face(img: np.ndarray, kps: np.ndarray, size: int = 112) -> np.ndarray:
    m = similarity_transform(kps.astype(np.float32), ARCFACE_TEMPLATE * (size / 112.0))
    return cv2.warpAffine(img, m, (size, size), borderValue=0.0)


class FaceDetector:
    """SCRFD-10G: 3 feature maps (strides 8, 16, 32) with 2 anchors per cell."""

    strides = (8, 16, 32)
    anchors_per_cell = 2

    def __init__(self, path, input_size: int = 640, threshold: float = 0.5, nms_iou: float = 0.4):
        self.session = _session(path)
        self.input_name = self.session.get_inputs()[0].name
        self.output_names = [o.name for o in self.session.get_outputs()]
        if len(self.output_names) != 9:
            raise ValueError(f"unexpected SCRFD model: {len(self.output_names)} outputs")
        self.input_size, self.threshold, self.nms_iou = input_size, threshold, nms_iou
        self._centers: dict[tuple[int, int], np.ndarray] = {}

    def _anchor_centers(self, rows: int, cols: int, stride: int) -> np.ndarray:
        key = (rows, stride)
        if key not in self._centers:
            ys, xs = np.mgrid[:rows, :cols]
            centers = (np.stack([xs, ys], axis=-1).reshape(-1, 2) * stride).astype(np.float32)
            self._centers[key] = np.repeat(centers, self.anchors_per_cell, axis=0)
        return self._centers[key]

    def detect(self, img: np.ndarray) -> list[Face]:
        size = self.input_size
        h, w = img.shape[:2]
        scale = size / max(h, w)  # fit the frame into a size x size square, top-left aligned
        nh, nw = int(round(h * scale)), int(round(w * scale))
        canvas = np.zeros((size, size, 3), dtype=np.uint8)
        canvas[:nh, :nw] = cv2.resize(img, (nw, nh))
        blob = ((canvas[:, :, ::-1].astype(np.float32) - 127.5) / 128.0).transpose(2, 0, 1)[None]
        outs = self.session.run(self.output_names, {self.input_name: np.ascontiguousarray(blob)})

        boxes, scores, kpss = [], [], []
        for i, stride in enumerate(self.strides):
            score = outs[i].reshape(-1)
            dist = outs[i + 3].reshape(-1, 4) * stride
            kdist = outs[i + 6].reshape(-1, 10) * stride
            centers = self._anchor_centers(size // stride, size // stride, stride)
            keep = np.where(score >= self.threshold)[0]
            if not keep.size:
                continue
            c, d, k = centers[keep], dist[keep], kdist[keep]
            boxes.append(np.stack([c[:, 0] - d[:, 0], c[:, 1] - d[:, 1], c[:, 0] + d[:, 2], c[:, 1] + d[:, 3]], axis=1))
            kpss.append((k.reshape(-1, 5, 2) + c[:, None, :]))
            scores.append(score[keep])
        if not boxes:
            return []
        boxes_a, scores_a, kps_a = np.concatenate(boxes) / scale, np.concatenate(scores), np.concatenate(kpss) / scale
        keep = nms(boxes_a, scores_a, self.nms_iou)
        return [Face(bbox=boxes_a[i].astype(np.float32), score=float(scores_a[i]), kps=kps_a[i].astype(np.float32)) for i in keep]


class FaceRecogniser:
    """ArcFace ResNet-50 trained on WebFace600K: aligned 112x112 face -> unit-length 512-d vector."""

    def __init__(self, path):
        self.session = _session(path)
        self.input_name = self.session.get_inputs()[0].name

    def embed(self, img: np.ndarray, faces: list[Face]) -> None:
        if not faces:
            return
        crops = np.stack([align_face(img, f.kps) for f in faces])  # N x 112 x 112 x 3, BGR
        blob = ((crops[..., ::-1].astype(np.float32) - 127.5) / 127.5).transpose(0, 3, 1, 2)
        vectors = self.session.run(None, {self.input_name: np.ascontiguousarray(blob)})[0]
        vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
        for face, vec in zip(faces, vectors):
            face.embedding = vec.astype(np.float32)


class FaceEngine:
    """Detector + recogniser. Faces narrower than `min_face` pixels are too small to recognise."""

    def __init__(self, det_size: int = 640, det_threshold: float = 0.5, min_face: int = 24):
        det_path, rec_path = ensure_models()
        self.detector = FaceDetector(det_path, input_size=det_size, threshold=det_threshold)
        self.recogniser = FaceRecogniser(rec_path)
        self.min_face = min_face

    def detect(self, img: np.ndarray) -> list[Face]:
        return self.detector.detect(img)

    def embed(self, img: np.ndarray, faces: list[Face]) -> None:
        self.recogniser.embed(img, [f for f in faces if f.width >= self.min_face])

    def from_photo(self, img: np.ndarray) -> Face | None:
        """The largest face in an enrolment photo, with its embedding, or None.

        Tightly cropped ID photos often cut through the face, which the detector misses,
        so the photo is retried with a grey margin around it.
        """
        for pad in (0.0, 0.5):
            work = img
            if pad:
                py, px = int(img.shape[0] * pad), int(img.shape[1] * pad)
                work = cv2.copyMakeBorder(img, py, py, px, px, cv2.BORDER_CONSTANT, value=(127, 127, 127))
            faces = self.detect(work)
            if faces:
                face = max(faces, key=lambda f: f.area)
                self.recogniser.embed(work, [face])
                face.picture = face_crop(work, face.bbox)
                return face
        return None
