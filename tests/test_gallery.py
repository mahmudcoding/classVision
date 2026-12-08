import numpy as np

from vision.gallery import Gallery

rng = np.random.default_rng(7)


def unit(v):
    return (v / np.linalg.norm(v)).astype(np.float32)


def near(base, noise=0.3):
    return unit(base + noise * unit(rng.normal(size=512)))


A, B = unit(rng.normal(size=512)), unit(rng.normal(size=512))


def test_each_face_gets_its_own_student():
    g = Gallery([(1, "Alice", [near(A), near(A)]), (2, "Bob", [near(B)])])
    m = g.match(np.stack([near(B), near(A)]), threshold=0.4)
    assert [x.student_id for x in m] == [2, 1]


def test_strangers_stay_unknown():
    g = Gallery([(1, "Alice", [near(A)])])
    m = g.match(np.stack([unit(rng.normal(size=512))]), threshold=0.4)
    assert m[0].student_id is None


def test_two_faces_cannot_be_the_same_student():
    g = Gallery([(1, "Alice", [A])])
    m = g.match(np.stack([near(A, 0.5), near(A, 0.1)]), threshold=0.3)
    assert [x.student_id for x in m] == [None, 1]  # the closer face wins


def test_students_without_templates_are_skipped():
    g = Gallery([(1, "Alice", []), (2, "Bob", [B])])
    assert len(g) == 1 and g.match(np.stack([near(B)]), 0.4)[0].student_id == 2
