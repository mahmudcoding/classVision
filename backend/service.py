"""Running classes: the timetable starts and ends them, and anyone of the course the camera
recognises at least once during the class is marked present (the time they were first seen is kept).

With auto-save on, faces the camera does not know become new, unnamed people (with a few face
pictures), so they can be named later on the People page.
"""

from __future__ import annotations

import queue
import threading
import time
from datetime import datetime, timedelta

import numpy as np
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from . import db
from .attendance import LABELS, Result, evaluate
from .models import Check, Course, FaceTemplate, Lecture, Override, Person, Sighting, Slot

DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
LOOK_EVERY_S = 3  # how often a running class writes down who the camera has newly recognised


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def iso(dt: datetime | None) -> str | None:
    return dt.isoformat(timespec="seconds") if dt else None


class Attendance:
    def __init__(self, live):
        self.live = live
        self._lock = threading.RLock()
        self._stop = threading.Event()  # stops the running class's seat checks
        self._quit = threading.Event()  # stops the timetable
        self._runner: threading.Thread | None = None
        self.camera_room = ""  # the room this camera is in; only its classes run ("" = any room)

    # ---- who the camera may recognise ------------------------------------------------------------
    def refresh_gallery(self) -> None:
        """During a class: only that course's people. Otherwise: everyone with face data (preview)."""
        with db.session() as s:
            lecture = self.live_lecture(s)
            people = lecture.course.people if lecture else s.scalars(select(Person)).all()
            entries = [(p.id, p.display, [t.vector for t in p.templates]) for p in people if p.consent and p.templates]
            unnamed = {p.id for p in people if not p.full_name}
        self.live.set_gallery(entries, unnamed)

    # ---- new faces become new people (auto-save) -------------------------------------------------------
    def start_auto_save(self) -> None:
        threading.Thread(target=self._auto_save_loop, daemon=True, name="auto-save").start()

    def _auto_save_loop(self) -> None:
        while not self._quit.is_set():
            try:
                candidate = self.live.candidates.get(timeout=1.0)
            except queue.Empty:
                continue
            try:
                self.save_new_person(candidate["samples"])
            except Exception as exc:  # keep saving later faces
                log(f"saving a new face failed: {exc!r}")

    def save_new_person(self, samples: list) -> int | None:
        """A face nobody knows becomes a new unnamed person, unless it matches someone after all
        (e.g. a person who is not in the running class's course, or was seen at an odd angle)."""
        threshold = getattr(self.live, "threshold", 0.4)
        vectors = [np.asarray(v, dtype=np.float32) for v, _ in samples]
        mean = np.mean(vectors, axis=0)
        mean /= np.linalg.norm(mean)
        with self._lock, db.session() as s:
            for p in s.scalars(select(Person)):
                if p.templates and max(float(t.vector @ mean) for t in p.templates) >= threshold:
                    return None
            person = Person(full_name="", auto=True, consent=True)
            person.templates = [FaceTemplate(embedding=v.astype(np.float32).tobytes(), image=img, source="auto")
                                for v, (_, img) in zip(vectors, samples)]
            s.add(person)
            s.commit()
            pid = person.id
        self.refresh_gallery()
        log(f"new face saved as Person {pid} ({len(samples)} samples)")
        return pid

    @staticmethod
    def live_lecture(s: Session) -> Lecture | None:
        return s.scalars(select(Lecture).where(Lecture.status == "live")).first()

    # ---- timetable ---------------------------------------------------------------------------------
    def _in_camera_room(self, slot: Slot) -> bool:
        return not self.camera_room or (slot.room or "") == self.camera_room

    def slots_now(self, s: Session, now: datetime) -> list[Slot]:
        t = now.time()
        return [x for x in s.scalars(select(Slot).where(Slot.weekday == now.weekday()).order_by(Slot.start))
                if x.start <= t < x.end and self._in_camera_room(x)]

    def slot_at(self, s: Session, now: datetime) -> Slot | None:
        """The class on now in the camera's room. With no room chosen, only when it is unambiguous."""
        on = self.slots_now(s, now)
        if not self.camera_room and len({x.room or "" for x in on}) > 1:
            return None  # several rooms have classes now: the camera's room decides which one
        return on[0] if on else None

    def next_slot(self, s: Session, now: datetime) -> tuple[Slot, datetime] | None:
        """The next class in the camera's room that has not started yet, with its start time."""
        best = None
        for slot in s.scalars(select(Slot)):
            if not self._in_camera_room(slot):
                continue
            start = datetime.combine(now.date() + timedelta(days=(slot.weekday - now.weekday()) % 7), slot.start)
            if start <= now:
                start += timedelta(days=7)
            if best is None or start < best[1]:
                best = (slot, start)
        return best

    def start_timetable(self) -> None:
        threading.Thread(target=self._timetable_loop, daemon=True, name="timetable").start()

    def _timetable_loop(self) -> None:
        while not self._quit.is_set():
            try:
                self.tick()
            except Exception as exc:  # keep the timetable running
                log(f"timetable check failed: {exc!r}")
            self._quit.wait(5)

    def tick(self, now: datetime | None = None) -> None:
        """Start the class the timetable says is on now, unless it has already been held today."""
        now = (now or datetime.now()).replace(microsecond=0)
        with self._lock, db.session() as s:
            if self.live_lecture(s):
                return  # its own runner ends it at its end time
            slot = self.slot_at(s, now)
            if slot is None:
                return
            start, end = datetime.combine(now.date(), slot.start), datetime.combine(now.date(), slot.end)
            if s.scalar(select(Lecture.id).where(Lecture.slot_id == slot.id, Lecture.starts_at == start)):
                return  # already held (perhaps ended early by hand)
            lecture = Lecture(course_id=slot.course_id, title=slot.course.title, room=slot.room, slot_id=slot.id,
                              starts_at=start, ends_at=end, observed_from=now, check_interval_s=LOOK_EVERY_S,
                              late_after_min=0, left_early_min=0)
            s.add(lecture)
            s.commit()
            s.refresh(lecture)
            self._begin(lecture)
            log(f"class {lecture.id} started by the timetable: {slot.course.code} in room {slot.room or '-'}, {start:%H:%M}-{end:%H:%M}")

    # ---- class lifecycle -------------------------------------------------------------------------------
    def _begin(self, lecture: Lecture) -> None:
        self.live.collect()  # forget anyone seen before the class started
        room = f"  ·  Room {lecture.room}" if lecture.room else ""
        self.live.set_lecture(f"{lecture.course.code} {lecture.course.title}{room}", lecture.starts_at, lecture.ends_at)
        self.live.hold(True)
        self.refresh_gallery()
        self._stop = threading.Event()
        self._runner = threading.Thread(target=self._run, args=(lecture.id, self._stop), daemon=True, name=f"class-{lecture.id}")
        self._runner.start()

    def _run(self, lecture_id: int, stop: threading.Event) -> None:
        with db.session() as s:
            ends = s.get(Lecture, lecture_id).ends_at
        every = timedelta(seconds=LOOK_EVERY_S)
        next_check = datetime.now() + every
        while not stop.is_set():
            now = datetime.now()
            if now >= ends:
                self.end(lecture_id, at=ends)
                return
            if now >= next_check:
                self.check(lecture_id, now)
                next_check = now + every
            stop.wait(min(1.0, max(0.05, (min(next_check, ends) - datetime.now()).total_seconds())))

    def check(self, lecture_id: int, now: datetime | None = None) -> None:
        """Mark present everyone of the course recognised since the last look (first sighting only)."""
        now = now or datetime.now()
        with self._lock, db.session() as s:
            lecture = s.get(Lecture, lecture_id)
            if lecture is None or lecture.status != "live":
                return
            members = {p.id: p.display for p in lecture.course.people}
            already = set(s.scalars(select(Sighting.student_id).where(Sighting.lecture_id == lecture_id)))
            new = {pid: v for pid, v in self.live.collect().items() if pid in members and pid not in already}
            if not new:
                return
            look = Check(lecture_id=lecture_id, ts=now.replace(microsecond=0), faces=int(self.live.stats.get("faces", 0)), recognised=len(new))
            s.add(look)
            s.flush()
            for pid, (first, last, score) in new.items():
                s.add(Sighting(check_id=look.id, lecture_id=lecture_id, student_id=pid, first_seen=first, last_seen=last, score=round(score, 3)))
            s.commit()
        log(f"marked present: {', '.join(sorted(members[pid] for pid in new))}")

    def end(self, lecture_id: int, at: datetime | None = None) -> None:
        with self._lock:
            with db.session() as s:
                lecture = s.get(Lecture, lecture_id)
                if lecture is None or lecture.status != "live":
                    return
                end_at = min(at or datetime.now(), lecture.ends_at).replace(microsecond=0)
            self.check(lecture_id, end_at)  # last look before closing
            with db.session() as s:
                lecture = s.get(Lecture, lecture_id)
                lecture.status, lecture.ended_at = "ended", end_at
                s.commit()
            self._stop.set()
            self.live.hold(False)
            self.live.set_lecture(None)
            self.refresh_gallery()
            log(f"class {lecture_id} ended at {end_at:%H:%M:%S}")

    def resume(self) -> None:
        """After a restart: continue a class that is still on, close one whose time is over."""
        with db.session() as s:
            lecture = self.live_lecture(s)
            if lecture is None:
                return
            if datetime.now() < lecture.ends_at:
                log(f"resuming class {lecture.id}")
                self._begin(lecture)
                return
            last = s.scalar(select(func.max(Check.ts)).where(Check.lecture_id == lecture.id))
            lecture.status, lecture.ended_at = "ended", min(lecture.ends_at, last or lecture.ends_at)
            s.commit()

    def shutdown(self) -> None:
        self._quit.set()
        self._stop.set()

    # ---- views ----------------------------------------------------------------------------------------------
    @staticmethod
    def slot_out(slot: Slot, now: datetime | None = None) -> dict:
        now = now or datetime.now()
        return {
            "id": slot.id, "course": {"id": slot.course.id, "code": slot.course.code, "title": slot.course.title},
            "room": slot.room or "", "weekday": slot.weekday, "day": DAYS[slot.weekday],
            "start": slot.start.strftime("%H:%M"), "end": slot.end.strftime("%H:%M"),
            "groups": slot.groups or "", "source": slot.source or "",
            "now": slot.weekday == now.weekday() and slot.start <= now.time() < slot.end,
        }

    # ---- importing a timetable ---------------------------------------------------------------------------
    def import_timetable(self, planned: dict) -> dict:
        """Courses are added (or their titles updated) by code. Entries from an earlier import are
        replaced; your own entries stay, and an imported class that would overlap one of them in
        the same room is discarded."""
        discarded = list(planned["discarded"])
        with self._lock, db.session() as s:
            courses = {c.code: c for c in s.scalars(select(Course))}
            added, updated = set(), set()
            for c in planned["classes"]:
                course = courses.get(c.code)
                if course is None:
                    course = courses[c.code] = Course(code=c.code, title=c.title)
                    s.add(course)
                    added.add(c.code)
                elif course.title != c.title and c.code not in added:
                    course.title = c.title
                    updated.add(c.code)
            s.flush()
            replaced = s.execute(delete(Slot).where(Slot.source == "edupage")).rowcount
            own = list(s.scalars(select(Slot)))
            imported = 0
            for c in planned["classes"]:
                clash = next((x for x in own if (x.room or "") == c.room and x.weekday == c.weekday and x.start < c.end and c.start < x.end), None)
                if clash:
                    discarded.append({"class": c.describe(), "reason": f"overlaps your entry {clash.course.code} in the same room"})
                    continue
                s.add(Slot(course_id=courses[c.code].id, room=c.room, weekday=c.weekday, start=c.start, end=c.end,
                           groups=c.groups or None, source="edupage", external_id=c.external_id))
                imported += 1
            s.commit()
        log(f"imported '{planned['name']}': {imported} classes, {len(added)} new courses, {len(discarded)} discarded")
        self.tick()
        return {"timetable": planned["name"], "school": planned["school"], "classes": imported, "replaced": replaced,
                "courses_added": len(added), "courses_updated": len(updated),
                "rooms": sorted({c.room for c in planned["classes"] if c.room}), "discarded": discarded}

    def lecture_info(self, lecture: Lecture, counts: dict | None = None) -> dict:
        now = datetime.now()
        end = lecture.ended_at or lecture.ends_at
        return {
            "id": lecture.id, "title": lecture.title, "status": lecture.status, "room": lecture.room or "",
            "course": {"id": lecture.course.id, "code": lecture.course.code, "title": lecture.course.title},
            "starts_at": iso(lecture.starts_at), "ends_at": iso(lecture.ends_at), "ended_at": iso(lecture.ended_at),
            "elapsed_s": max(0, round((min(now, end) - lecture.starts_at).total_seconds())),
            "duration_s": round((lecture.ends_at - lecture.starts_at).total_seconds()),
            "counts": counts,
        }

    def results(self, s: Session, lecture: Lecture) -> list[tuple[Person, Result, Override | None]]:
        first: dict[int, datetime] = {}
        for sg in s.scalars(select(Sighting).where(Sighting.lecture_id == lecture.id)):
            if sg.student_id not in first or sg.first_seen < first[sg.student_id]:
                first[sg.student_id] = sg.first_seen
        overrides = {o.student_id: o for o in s.scalars(select(Override).where(Override.lecture_id == lecture.id))}
        live = lecture.status == "live"
        return [(p, evaluate(first.get(p.id), live), overrides.get(p.id)) for p in lecture.course.people]

    @staticmethod
    def counts(rows: list[tuple[Person, Result, Override | None]], live: bool) -> dict:
        out = {"enrolled": len(rows), "present": 0, "absent": 0, "excused": 0, "not_seen": 0}
        for _, r, o in rows:
            status = o.status if o else r.status
            out[status] += 1
            if live and not o and r.live == "not_seen":
                out["not_seen"] += 1
        return out

    def lecture_view(self, s: Session, lecture: Lecture) -> dict:
        rows = self.results(s, lecture)
        live = lecture.status == "live"
        out_rows = []
        for p, r, o in rows:
            status = o.status if o else r.status
            label = LABELS[status] + (" (corrected)" if o else "")
            if live and not o and r.live == "not_seen":
                label = LABELS["not_seen"]
            out_rows.append({
                "person_id": p.id, "name": p.display, "named": bool(p.full_name), "has_face": bool(p.consent and p.templates),
                "status": status, "status_label": label, "live": r.live, "seen_at": iso(r.seen_at),
                "override": {"status": o.status, "note": o.note} if o else None,
            })
        out_rows.sort(key=lambda row: (row["seen_at"] is None, row["name"].lower()))
        return {"class": self.lecture_info(lecture, self.counts(rows, live)), "rows": out_rows}
