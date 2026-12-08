from datetime import datetime

from backend.attendance import evaluate

SEEN = datetime(2026, 12, 8, 10, 37)


def test_seen_once_during_the_class_is_present():
    r = evaluate(SEEN, live=False)
    assert r.status == "present" and r.seen_at == SEEN


def test_never_seen_is_absent():
    r = evaluate(None, live=False)
    assert r.status == "absent" and r.seen_at is None


def test_while_the_class_runs():
    assert evaluate(None, live=True).live == "not_seen"
    assert evaluate(SEEN, live=True).live == "present"
