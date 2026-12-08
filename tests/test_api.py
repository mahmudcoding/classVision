import queue
from datetime import datetime, time, timedelta

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from backend import db
from backend.api import create_app
from backend.models import Sighting
from sqlalchemy import func, select

rng = np.random.default_rng(3)
PICTURE = cv2.imencode(".jpg", np.full((40, 40, 3), 128, np.uint8))[1].tobytes()


def unit(v):
    return (v / np.linalg.norm(v)).astype(np.float32)


class FakeLive:
    """Stands in for the camera pipeline."""

    threshold = 0.4

    def __init__(self):
        self.gallery, self.unnamed, self.window, self.samples = [], set(), {}, []
        self.stats, self.source, self.held, self.title = {"faces": 0}, "0", False, None
        self.auto_save, self.candidates = True, queue.Queue()

    def start(self): pass
    def shutdown(self): pass
    def touch(self): pass
    def flash(self): pass
    def hold(self, on): self.held = on
    def set_lecture(self, title, start=None, end=None): self.title = title
    def set_source(self, source, label=None): self.source = source
    def photo_face(self, img): return None
    def latest_jpeg(self): return 0, None
    def capture(self, seconds=3.0, max_samples=8): return list(self.samples)

    def set_gallery(self, people, unnamed=None):
        self.gallery, self.unnamed = people, set(unnamed or ())

    def status(self):
        return {"source": self.source, "source_label": f"camera {self.source}", "running": True, "error": None,
                "size": [1280, 720], "camera_fps": 30.0, "faces": 0, "recognised": 0, "fps": 20.0, "gallery": len(self.gallery)}

    def collect(self):
        window, self.window = self.window, {}
        return window


@pytest.fixture
def ctx(tmp_path):
    live = FakeLive()
    app = create_app(live=live, database_url=f"sqlite:///{tmp_path / 'test.db'}")
    with TestClient(app) as client:
        yield client, live, app.state.service


def face_samples(base, n=5, picture=None):
    return [(unit(base + 0.25 * unit(rng.normal(size=512))), picture) for _ in range(n)]


def hm(t: datetime) -> str:
    return t.strftime("%H:%M")


def test_timetable_starts_the_class_and_statuses(ctx):
    client, live, service = ctx
    now = datetime.now()
    if not time(0, 5) <= now.time() <= time(23, 20):
        pytest.skip("the test class must not cross midnight")

    course = client.post("/api/courses", json={"code": "SE-301", "title": "Software Design"}).json()
    ids = {name: client.post("/api/people", json={"name": name}).json()["id"] for name in ["Ali", "Vali", "Gani", "Outsider"]}
    for name in ["Ali", "Vali", "Gani"]:
        course = client.post(f"/api/courses/{course['id']}/people", json={"person_id": ids[name]}).json()
    assert [p["display"] for p in course["people"]] == ["Ali", "Gani", "Vali"]

    faces = {name: unit(rng.normal(size=512)) for name in ["Ali", "Vali", "Outsider"]}
    for name in faces:
        live.samples = face_samples(faces[name])
        assert client.post(f"/api/people/{ids[name]}/enrol").json()["saved"] == 5
    live.samples = face_samples(faces["Ali"])  # the same face again under another name
    r = client.post(f"/api/people/{ids['Gani']}/enrol")
    assert r.status_code == 409 and "already saved as Ali" in r.json()["detail"]
    assert client.get("/api/schedule/now").json()["class"] is None

    # a timetable slot that started 2 minutes ago: the class starts at once
    slot = {"course_id": course["id"], "room": "214", "weekday": now.weekday(),
            "start": hm(now - timedelta(minutes=2)), "end": hm(now + timedelta(minutes=30))}
    assert client.post("/api/timetable", json=slot).status_code == 201
    current = client.get("/api/schedule/now").json()["class"]
    assert current and current["room"] == "214" and current["course"]["code"] == "SE-301"
    assert live.held and {g[0] for g in live.gallery} == {ids["Ali"], ids["Vali"]}  # only this course now

    overlap = {**slot, "start": hm(now), "end": hm(now + timedelta(minutes=40))}
    assert client.post("/api/timetable", json=overlap).status_code == 409
    assert client.post("/api/timetable", json={**slot, "weekday": (now.weekday() + 1) % 7, "start": "11:00", "end": "10:00"}).status_code == 422

    t = lambda m: now + timedelta(minutes=m)  # noqa: E731
    for minute in range(10):
        window = {ids["Ali"]: (t(minute), t(minute + 0.9), 0.8), ids["Outsider"]: (t(minute), t(minute + 0.5), 0.9)}
        if minute == 5:
            window[ids["Vali"]] = (t(5), t(5.5), 0.7)  # seen once, briefly: still present
        live.window = window
        service.check(current["id"], t(minute + 1))
        if minute == 2:
            during = {r["name"]: r for r in client.get(f"/api/classes/{current['id']}").json()["rows"]}
            assert during["Ali"]["status"] == "present" and during["Vali"]["status_label"] == "Not seen yet"

    with db.session() as s:  # only each person's first sighting is kept
        assert s.scalar(select(func.count()).select_from(Sighting).where(Sighting.lecture_id == current["id"])) == 2
    service.end(current["id"], at=t(10))

    view = client.get(f"/api/classes/{current['id']}").json()
    rows = {r["name"]: r for r in view["rows"]}
    assert "Outsider" not in rows  # not in the course: never recorded
    assert rows["Ali"]["status"] == "present" and rows["Ali"]["seen_at"] == t(0).isoformat(timespec="seconds")
    assert rows["Vali"]["status"] == "present"
    assert rows["Gani"]["status"] == "absent" and not rows["Gani"]["has_face"]
    counts = view["class"]["counts"]
    assert (counts["present"], counts["absent"], counts["enrolled"]) == (2, 1, 3) and not live.held

    service.tick()  # the slot is still on, but today's class was held: no second class
    assert client.get("/api/schedule/now").json()["class"] is None
    assert len(client.get("/api/classes").json()) == 1

    fixed = client.put(f"/api/classes/{current['id']}/attendance/{ids['Gani']}", json={"status": "excused", "note": "doctor"}).json()
    assert {r["name"]: r for r in fixed["rows"]}["Gani"]["status_label"] == "Excused (corrected)"
    csv = client.get(f"/api/classes/{current['id']}/export.csv").text
    assert csv.startswith("name,status,seen_at") and "Ali,Present" in csv.replace('"', "") and "Excused" in csv


def test_new_faces_are_saved_named_and_merged(ctx):
    client, live, service = ctx
    mum, dad = unit(rng.normal(size=512)), unit(rng.normal(size=512))

    first = service.save_new_person(face_samples(mum, picture=PICTURE))
    assert first and service.save_new_person(face_samples(mum)) is None  # same face again: no duplicate
    people = client.get("/api/people").json()
    assert len(people) == 1 and people[0]["display"] == f"Person {first}" and not people[0]["named"] and people[0]["auto"]
    assert first in live.unnamed  # drawn as "Person N" until named

    picture = people[0]["pictures"][0]
    assert client.get(f"/api/faces/{picture}.jpg").content == PICTURE
    assert client.patch(f"/api/people/{first}", json={"name": "Mum"}).json()["display"] == "Mum"
    assert live.unnamed == set()

    second = service.save_new_person(face_samples(dad))  # someone else becomes a second person
    again = client.post("/api/people", json={"name": "Dad"}).json()["id"]  # ...who was also added by hand
    merged = client.post(f"/api/people/{second}/merge", json={"into_id": again}).json()
    assert merged["display"] == "Dad" and merged["faces"] == 5
    assert [p["display"] for p in client.get("/api/people").json()] == ["Dad", "Mum"]

    left = client.delete(f"/api/faces/{picture}").json()
    assert left["faces"] == 4 and len(left["pictures"]) == 4 and picture not in left["pictures"]

    assert client.put("/api/settings/auto-save", json={"enabled": False}).json() == {"enabled": False}
    assert live.auto_save is False and client.get("/api/settings/auto-save").json() == {"enabled": False}


def test_course_crud_and_members(ctx):
    client, _, _ = ctx
    course = client.post("/api/courses", json={"code": "CS-101", "title": "Intro"}).json()
    assert client.post("/api/courses", json={"code": "CS-101", "title": "Again"}).status_code == 409
    pid = client.post("/api/people", json={"name": "Lola"}).json()["id"]
    assert client.post(f"/api/courses/{course['id']}/people", json={"person_id": pid}).json()["people"][0]["id"] == pid
    renamed = client.patch(f"/api/courses/{course['id']}", json={"title": "Introduction to Programming"}).json()
    assert renamed["title"] == "Introduction to Programming" and renamed["code"] == "CS-101"
    assert client.delete(f"/api/courses/{course['id']}/people/{pid}").json()["people"] == []
    client.post("/api/timetable", json={"course_id": course["id"], "weekday": 2, "start": "09:00", "end": "10:20"})
    assert len(client.get("/api/timetable").json()) == 1
    assert client.delete(f"/api/courses/{course['id']}").status_code == 204
    assert client.get("/api/timetable").json() == []  # its timetable goes with it
    assert client.get("/api/people").json()[0]["display"] == "Lola"  # people stay


def test_opting_out_deletes_face_data(ctx):
    client, live, _ = ctx
    pid = client.post("/api/people", json={"name": "Opted Out", "consent": False}).json()["id"]
    live.samples = face_samples(unit(rng.normal(size=512)))
    enrolled = client.post(f"/api/people/{pid}/enrol").json()["person"]
    assert enrolled["faces"] == 5 and enrolled["consent"] and len(live.gallery) == 1
    assert client.patch(f"/api/people/{pid}", json={"consent": False}).json()["faces"] == 0
    assert live.gallery == []


def test_no_clear_face_is_rejected(ctx):
    client, live, _ = ctx
    pid = client.post("/api/people", json={"name": "Blurry"}).json()["id"]
    live.samples = []
    r = client.post(f"/api/people/{pid}/enrol")
    assert r.status_code == 422 and "No clear face" in r.json()["detail"]


def test_dashboard_is_served(ctx):
    client, _, _ = ctx
    assert "People" in client.get("/").text
    assert client.get("/api/camera").json()["source"] == "0"
