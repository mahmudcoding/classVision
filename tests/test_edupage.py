from datetime import datetime, time, timedelta

import pytest
from fastapi.testclient import TestClient

from backend import edupage
from backend.api import create_app
from tests.test_api import FakeLive

PERIODS = [{"period": str(i + 1), "starttime": f"{8 + (30 + 30 * i) // 60:02d}:{(30 + 30 * i) % 60:02d}",
            "endtime": f"{8 + (60 + 30 * i) // 60:02d}:{(60 + 30 * i) % 60:02d}"} for i in range(27)]  # 08:30, 09:00, ...


def raw_timetable():
    """A small EduPage timetable: periods are 30 minutes from 08:30."""
    return {"school": "newuu", "name": "Fall 2026 Timetable", "tables": {
        "periods": PERIODS,
        "subjects": [{"id": "s1", "short": "CS101", "name": "Programming"}, {"id": "s2", "short": "MATH111", "name": "Calculus"},
                     {"id": "s3", "short": "MD101", "name": "Media A"}, {"id": "s4", "short": "MD101", "name": "Media B"}],
        "classrooms": [{"id": "r1", "short": "UCA214"}, {"id": "r2", "short": "MATH104 "}],
        "classes": [{"id": "g1", "short": "FCS 1"}, {"id": "g2", "short": "FCS 2"}],
        "lessons": [{"id": "l1", "subjectid": "s1", "classids": ["g1"], "durationperiods": 4},
                    {"id": "l1b", "subjectid": "s1", "classids": ["g2"], "durationperiods": 4},
                    {"id": "l2", "subjectid": "s2", "classids": ["g1", "g2"], "durationperiods": 2},
                    {"id": "l3", "subjectid": "s3", "classids": [], "durationperiods": 2},
                    {"id": "l4", "subjectid": "s4", "classids": [], "durationperiods": 2}],
        "cards": [{"id": "c1", "lessonid": "l1", "period": "1", "days": "100000", "classroomids": ["r1"]},     # Mon 08:30-10:30 UCA214
                  {"id": "c1b", "lessonid": "l1b", "period": "1", "days": "100000", "classroomids": ["r1"]},   # same class, other group
                  {"id": "c2", "lessonid": "l2", "period": "1", "days": "100000", "classroomids": ["r2"]},     # same time, other room: fine
                  {"id": "c3", "lessonid": "l3", "period": "3", "days": "010000", "classroomids": ["r1"]},     # Tue 09:30-10:30 UCA214
                  {"id": "c4", "lessonid": "l4", "period": "4", "days": "010000", "classroomids": ["r1"]}],    # Tue 10:00-11:00: clashes
    }}


def test_plan_maps_lessons_to_class_times_and_discards_same_room_overlaps():
    p = edupage.plan(raw_timetable())
    classes = {(c.code, c.weekday, c.start, c.room): c for c in p["classes"]}
    cs = classes[("CS101", 0, time(8, 30), "UCA214")]
    assert cs.end == time(10, 30) and cs.groups == "FCS 1, FCS 2"  # listed once per group: merged
    assert ("MATH111", 0, time(8, 30), "MATH104") in classes  # parallel class in another room is kept
    assert len(p["classes"]) == 2
    assert sorted(d["class"].split(" ·")[0] for d in p["discarded"]) == ["MD101-1", "MD101-2"]  # the same-room overlap
    assert all("same room" in d["reason"] for d in p["discarded"])


def test_school_names():
    assert edupage.school_name("https://newuu.edupage.org/timetable/") == "newuu"
    assert edupage.school_name("newuu") == "newuu"
    with pytest.raises(edupage.EduPageError):
        edupage.school_name("not a school!")


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(edupage, "fetch", lambda school, today=None: raw_timetable())
    app = create_app(live=FakeLive(), database_url=f"sqlite:///{tmp_path / 'test.db'}")
    with TestClient(app) as c:
        yield c, app.state.service


def test_import_adds_courses_and_class_times_and_reimport_replaces_them(client):
    c, _ = client
    r = c.post("/api/import/edupage", json={"school": "newuu.edupage.org"}).json()
    assert (r["classes"], r["courses_added"], len(r["discarded"])) == (2, 2, 2)
    assert {x["code"] for x in c.get("/api/courses").json()} == {"CS101", "MATH111"}
    assert c.get("/api/rooms").json() == ["MATH104", "UCA214"]
    own = c.post("/api/timetable", json={"course_id": c.get("/api/courses").json()[0]["id"], "room": "UCA214",
                                         "weekday": 4, "start": "08:30", "end": "10:00"})
    assert own.status_code == 201
    again = c.post("/api/import/edupage", json={"school": "newuu"}).json()
    assert again["replaced"] == 2 and again["classes"] == 2 and again["courses_added"] == 0
    slots = c.get("/api/timetable").json()
    assert len(slots) == 3 and sum(s["source"] == "edupage" for s in slots) == 2  # your own entry stays


def test_classes_in_different_rooms_may_overlap_but_not_in_the_same_room(client):
    c, _ = client
    cid = c.post("/api/courses", json={"code": "X1", "title": "X"}).json()["id"]
    base = {"course_id": cid, "weekday": 2, "start": "10:00", "end": "11:00"}
    assert c.post("/api/timetable", json={**base, "room": "A"}).status_code == 201
    assert c.post("/api/timetable", json={**base, "room": "B"}).status_code == 201
    assert c.post("/api/timetable", json={**base, "room": "A", "start": "10:30", "end": "12:00"}).status_code == 409


def test_the_camera_room_decides_which_class_runs(client):
    c, service = client
    now = datetime.now()
    if not time(0, 5) <= now.time() <= time(23, 20):
        pytest.skip("the test class must not cross midnight")
    cid = c.post("/api/courses", json={"code": "X1", "title": "X"}).json()["id"]
    hm = lambda t: t.strftime("%H:%M")  # noqa: E731
    c.put("/api/settings/camera-room", json={"room": "elsewhere"})  # so nothing starts while the classes are added
    for room in ("A", "B"):  # two classes on now, in two rooms
        c.post("/api/timetable", json={"course_id": cid, "room": room, "weekday": now.weekday(),
                                       "start": hm(now - timedelta(minutes=5)), "end": hm(now + timedelta(minutes=30))})
    assert c.get("/api/schedule/now").json()["class"] is None
    c.put("/api/settings/camera-room", json={"room": ""})  # any room: ambiguous now
    status = c.get("/api/schedule/now").json()
    assert status["class"] is None and status["choose_room"]  # which room? the camera does not know yet
    assert c.put("/api/settings/camera-room", json={"room": "B"}).json() == {"room": "B"}
    running = c.get("/api/schedule/now").json()["class"]
    assert running and running["room"] == "B"
