"""Matching face embeddings against the enrolled students.

Each student has one or more templates (embeddings from enrolment). A face's score for a
student is its best cosine similarity to any of that student's templates. Faces are then
assigned one-to-one: the most similar (face, student) pair first, so two faces can never
both be the same student.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass
class Match:
    student_id: int | None  # None = nobody above the threshold
    score: float  # best similarity found, even when below the threshold


class Gallery:
    def __init__(self, students: list[tuple[int, str, list[np.ndarray]]]):
        """students: (student_id, name, [512-d templates]); students without templates are skipped."""
        students = [s for s in students if s[2]]
        self.student_ids = [sid for sid, _, _ in students]
        self.names = {sid: name for sid, name, _ in students}
        templates = [np.asarray(t, dtype=np.float32) for _, _, ts in students for t in ts]
        self.templates = np.vstack(templates) if templates else np.zeros((0, 512), np.float32)
        self.owner = np.array([i for i, (_, _, ts) in enumerate(students) for _ in ts], dtype=np.int64)

    def __len__(self) -> int:
        return len(self.student_ids)

    def scores(self, embeddings: np.ndarray) -> np.ndarray:
        """faces x students matrix of best similarity per student."""
        sims = embeddings @ self.templates.T  # faces x templates
        out = np.full((len(embeddings), len(self)), -1.0, dtype=np.float32)
        for j in range(len(self)):
            out[:, j] = sims[:, self.owner == j].max(axis=1)
        return out

    def match(self, embeddings: np.ndarray, threshold: float) -> list[Match]:
        if not len(embeddings):
            return []
        if not len(self):
            return [Match(None, 0.0) for _ in embeddings]
        scores = self.scores(embeddings)
        best = scores.max(axis=1)
        result = [Match(None, float(b)) for b in best]
        taken: set[int] = set()
        for flat in np.argsort(scores, axis=None)[::-1]:
            f, s = divmod(int(flat), scores.shape[1])
            if scores[f, s] < threshold:
                break
            if result[f].student_id is not None or s in taken:
                continue
            result[f] = Match(self.student_ids[s], float(scores[f, s]))
            taken.add(s)
        return result
