import numpy as np

from vision.faces import Face
from vision.live import LiveVision
from vision.tracker import Track

rng = np.random.default_rng(11)
FRAME = np.full((480, 640, 3), 90, np.uint8)


def unit(v):
    return (v / np.linalg.norm(v)).astype(np.float32)


def track_of(base):
    face = Face(bbox=np.array([100, 100, 220, 250], np.float32), score=0.9, kps=np.zeros((5, 2), np.float32),
                embedding=unit(base))
    t = Track(face=face)
    t.born = 0.0
    return t


def watch(lv, t, base, seconds, matched=None):
    for i in range(int(seconds / 0.4)):
        t.face.embedding = unit(base + 0.1 * unit(rng.normal(size=512)))
        t.votes.append((matched, 0.8 if matched else 0.1))
        t.student_id = matched
        lv._collect_new_faces(FRAME, [t], 0.4 * (i + 1))


def test_an_unknown_face_is_offered_once_as_a_new_person():
    lv = LiveVision()
    lv.auto_save = True
    base = unit(rng.normal(size=512))
    t = track_of(base)
    watch(lv, t, base, seconds=4.0)
    assert lv.candidates.qsize() == 1 and t.submitted
    samples = lv.candidates.get()["samples"]
    assert 4 <= len(samples) <= 8 and all(picture for _, picture in samples)


def test_recognised_faces_and_brief_glimpses_are_not_offered():
    lv = LiveVision()
    lv.auto_save = True
    known = unit(rng.normal(size=512))
    watch(lv, track_of(known), known, seconds=4.0, matched=7)  # someone the camera knows
    glimpse = unit(rng.normal(size=512))
    watch(lv, track_of(glimpse), glimpse, seconds=1.0)  # seen too briefly
    assert lv.candidates.empty()
