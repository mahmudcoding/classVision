"""Following faces from frame to frame, and deciding who each one is.

A track is one face followed over time by box overlap. Recognition runs on a track now and
then (not every frame); the track's identity is a vote over its last few recognitions, so a
single bad frame (blur, head turn) does not flip a name.
"""

from __future__ import annotations

import itertools
import time
from collections import Counter, deque
from dataclasses import dataclass, field

import numpy as np

from .faces import Face

_ids = itertools.count(1)


def iou(a: np.ndarray, b: np.ndarray) -> float:
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return float(inter / union) if union > 0 else 0.0


@dataclass
class Track:
    face: Face
    id: int = field(default_factory=lambda: next(_ids))
    misses: int = 0
    last_recognised: float = -1e9
    votes: deque = field(default_factory=lambda: deque(maxlen=5))  # (student_id | None, score)
    student_id: int | None = None
    score: float = 0.0
    born: float = field(default_factory=time.time)
    samples: list = field(default_factory=list)  # (embedding, face picture) while nobody is recognised
    last_sample: float = 0.0
    submitted: bool = False  # already offered as a new person

    @property
    def bbox(self) -> np.ndarray:
        return self.face.bbox

    def needs_recognition(self, now: float) -> bool:
        wait = 1.5 if self.student_id is not None else 0.4  # unknown faces are retried sooner
        return self.misses == 0 and now - self.last_recognised >= wait

    def add_vote(self, student_id: int | None, score: float, now: float) -> None:
        self.votes.append((student_id, score))
        self.last_recognised = now
        counts = Counter(sid for sid, _ in self.votes if sid is not None)
        if counts:
            sid, n = counts.most_common(1)[0]
            best = max(s for v, s in self.votes if v == sid)
            if n >= 2 or best >= 0.5 or (len(self.votes) == 1 and best >= 0.45):
                self.student_id, self.score = sid, best
                return
        if sum(1 for v, _ in self.votes if v is None) >= 3:
            self.student_id, self.score = None, 0.0


class Tracker:
    def __init__(self, min_iou: float = 0.25, max_misses: int = 6):
        self.tracks: list[Track] = []
        self.min_iou, self.max_misses = min_iou, max_misses

    def update(self, faces: list[Face]) -> list[Track]:
        pairs = sorted(
            ((iou(t.bbox, f.bbox), ti, fi) for ti, t in enumerate(self.tracks) for fi, f in enumerate(faces)), reverse=True
        )
        used_t, used_f = set(), set()
        for overlap, ti, fi in pairs:
            if overlap < self.min_iou:
                break
            if ti in used_t or fi in used_f:
                continue
            used_t.add(ti), used_f.add(fi)
            track = self.tracks[ti]
            track.face, track.misses = faces[fi], 0
        kept = []
        for ti, track in enumerate(self.tracks):
            if ti not in used_t:
                track.misses += 1
            if track.misses <= self.max_misses:
                kept.append(track)
        kept += [Track(face=faces[fi]) for fi in range(len(faces)) if fi not in used_f]
        self.tracks = kept
        return kept

    def resolve_duplicates(self) -> None:
        """Two visible faces cannot be the same student: the weaker claim loses its name."""
        by_student: dict[int, list[Track]] = {}
        for t in self.tracks:
            if t.student_id is not None and t.misses == 0:
                by_student.setdefault(t.student_id, []).append(t)
        for claims in by_student.values():
            for loser in sorted(claims, key=lambda t: t.score, reverse=True)[1:]:
                loser.student_id, loser.score = None, 0.0
                loser.votes.clear()
