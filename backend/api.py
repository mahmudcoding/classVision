"""HTTP API and the web dashboard."""

from __future__ import annotations

import asyncio
import base64
import csv
import io
from contextlib import asynccontextmanager
from datetime import datetime, time

import cv2
import numpy as np
from fastapi import Depends, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import config, db, edupage
from .attendance import LABELS, OVERRIDE_STATUSES
from .models import Course, FaceTemplate, Lecture, Override, Person, Setting, Sighting, Slot
from .service import DAYS, Attendance, iso, log


class PersonIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    consent: bool = True  # False = never recognise them


class PersonPatch(BaseModel):
    name: str | None = Field(None, max_length=120)  # "" = unnamed again
    consent: bool | None = None


class MergeIn(BaseModel):
    into_id: int  # the person to keep


class AutoSaveIn(BaseModel):
    enabled: bool


class CameraRoomIn(BaseModel):
    room: str = Field("", max_length=40)  # "" = any room


class EduPageIn(BaseModel):
    school: str = Field("newuu", min_length=1, max_length=200)  # "newuu" or "newuu.edupage.org"


class CourseIn(BaseModel):
    code: str = Field(min_length=1, max_length=32)
    title: str = Field(min_length=1, max_length=160)


class CoursePatch(BaseModel):
    code: str | None = Field(None, min_length=1, max_length=32)
    title: str | None = Field(None, min_length=1, max_length=160)


class CourseMember(BaseModel):
    person_id: int


class SlotIn(BaseModel):
    course_id: int
    room: str = Field("", max_length=40)
    weekday: int = Field(ge=0, le=6)  # 0 = Monday
    start: time
    end: time


class SlotPatch(BaseModel):
    course_id: int | None = None
    room: str | None = Field(None, max_length=40)
    weekday: int | None = Field(None, ge=0, le=6)
    start: time | None = None
    end: time | None = None


class OverrideIn(BaseModel):
    status: str | None = None  # None removes the correction
    note: str = Field("", max_length=300)


class CameraIn(BaseModel):
    source: str = Field(min_length=1, max_length=500)
    label: str | None = Field(None, max_length=200)  # e.g. "iPhone Camera"


class DashboardFiles(StaticFiles):
    """The dashboard files, always re-checked by the browser so an updated app never runs an old script."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


def get_setting(key: str, default: str | None) -> str | None:
    with db.session() as s:
        row = s.get(Setting, key)
        return row.value if row else default


def create_app(live=None, database_url: str | None = None) -> FastAPI:
    db.connect(database_url or config.DATABASE_URL)
    if live is None:
        from vision.live import LiveVision

        live = LiveVision(source=get_setting("camera", config.DEFAULT_CAMERA), threshold=config.MATCH_THRESHOLD,
                          det_size=config.DET_SIZE, blur_unknown=config.BLUR_UNKNOWN)
        live.set_source(live.source, label=get_setting("camera_label", None))
    live.auto_save = get_setting("auto_save", "1") == "1"
    service = Attendance(live)
    service.camera_room = get_setting("camera_room", "") or ""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        live.start()
        service.resume()
        service.refresh_gallery()
        service.start_timetable()
        service.start_auto_save()
        yield
        service.shutdown()
        live.shutdown()

    app = FastAPI(title="ClassVision", lifespan=lifespan)
    app.state.live, app.state.service = live, service
    open_streams: list[dict] = []
    MAX_STREAMS = 3

    # ---- helpers -------------------------------------------------------------------------------------
    def person_out(p: Person) -> dict:
        return {"id": p.id, "name": p.full_name, "display": p.display, "named": bool(p.full_name), "auto": bool(p.auto),
                "consent": p.consent, "faces": len(p.templates), "pictures": [t.id for t in p.templates if t.image][:8],
                "created_at": iso(p.created_at)}

    def course_out(c: Course) -> dict:
        now = datetime.now()
        return {"id": c.id, "code": c.code, "title": c.title,
                "people": [person_out(p) for p in sorted(c.people, key=lambda p: p.display.lower())],
                "slots": [service.slot_out(x, now) for x in sorted(c.slots, key=lambda x: (x.weekday, x.start))]}

    def get_or_404(s: Session, model, obj_id: int, what: str):
        obj = s.get(model, obj_id)
        if obj is None:
            raise HTTPException(404, f"{what} not found")
        return obj

    def check_slot(s: Session, slot: Slot) -> None:
        if slot.end <= slot.start:
            raise HTTPException(422, "The end time must be after the start time")
        if s.get(Course, slot.course_id) is None:
            raise HTTPException(404, "Course not found")
        for other in s.scalars(select(Slot).where(Slot.weekday == slot.weekday, Slot.id != (slot.id or 0))):
            same_room = (other.room or "") == (slot.room or "")
            if same_room and other.start < slot.end and slot.start < other.end:  # a room holds one class at a time
                raise HTTPException(409, f"Overlaps with {other.course.code} in room {other.room or '-'} on "
                                         f"{DAYS[other.weekday]} {other.start:%H:%M}-{other.end:%H:%M}")

    def data_url(jpeg: bytes | None) -> str | None:
        return "data:image/jpeg;base64," + base64.b64encode(jpeg).decode() if jpeg else None

    # ---- health and camera ---------------------------------------------------------------------------------
    @app.get("/api/health")
    def health():
        return {"ok": True}

    @app.get("/api/camera")
    def camera_status(s: Session = Depends(db.get_session)):
        live.touch()
        lecture = service.live_lecture(s)
        return {**live.status(), "class_id": lecture.id if lecture else None}

    @app.put("/api/camera")
    def set_camera(body: CameraIn, s: Session = Depends(db.get_session)):
        if service.live_lecture(s):
            raise HTTPException(409, "End the running class before changing the camera")
        for key, value in (("camera", body.source.strip()), ("camera_label", (body.label or "").strip())):
            row = s.get(Setting, key) or Setting(key=key, value="")
            row.value = value
            s.add(row)
        s.commit()
        live.set_source(body.source.strip(), label=(body.label or "").strip() or None)
        live.touch()
        log(f"camera set to {body.label or body.source}")
        return live.status()

    @app.get("/api/cameras")
    def list_cameras(s: Session = Depends(db.get_session)):
        """Cameras this computer can open, each with a snapshot, so you can tell which one is the phone."""
        if service.live_lecture(s):
            raise HTTPException(409, "End the running class before looking for cameras")
        from vision.camera import bridge_cameras, probe_cameras

        active = live.source.strip()
        if config.CAMERA_BRIDGE:  # started by ClassVision.app: it lists the cameras, iPhone included
            try:
                cams = bridge_cameras(config.CAMERA_BRIDGE)
            except OSError as exc:
                raise HTTPException(502, f"The app's camera service did not answer: {exc}")
            return [{"source": c["source"], "name": c["name"], "kind": c["kind"], "active": c["source"] == active,
                     "snapshot": data_url(c["snapshot"])} for c in cams]
        skip = {int(active)} if active.isdigit() and live.status()["running"] else set()
        out = [{"source": str(c["index"]), "name": f"Camera {c['index']}", "kind": f"{c['width']}×{c['height']}",
                "active": False, "snapshot": data_url(c["snapshot"])} for c in probe_cameras(skip=skip)]
        if skip:
            out.append({"source": active, "name": f"Camera {active}", "kind": "in use", "active": True,
                        "snapshot": data_url(live.latest_jpeg()[1])})
        return sorted(out, key=lambda c: c["source"])

    @app.get("/api/camera/stream")
    async def stream(request: Request):
        """The annotated live view (MJPEG): names on recognised people, "Unknown" on everyone else."""
        me = {"open": True}
        open_streams.append(me)
        for old in open_streams[:-MAX_STREAMS]:  # a newer viewer replaces the oldest stream
            old["open"] = False

        async def frames():
            last = -1
            try:
                while me["open"] and not await request.is_disconnected():
                    live.touch()
                    fid, jpeg = live.latest_jpeg()
                    if jpeg is not None and fid != last:
                        last = fid
                        yield b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: " + str(len(jpeg)).encode() + b"\r\n\r\n" + jpeg + b"\r\n"
                    await asyncio.sleep(0.03)
            finally:
                if me in open_streams:
                    open_streams.remove(me)

        return StreamingResponse(frames(), media_type="multipart/x-mixed-replace; boundary=frame",
                                 headers={"Cache-Control": "no-store"})

    # ---- people ------------------------------------------------------------------------------------------------
    @app.get("/api/people")
    def people(s: Session = Depends(db.get_session)):
        everyone = s.scalars(select(Person)).all()
        return [person_out(p) for p in sorted(everyone, key=lambda p: (bool(p.full_name), p.display.lower() if p.full_name else -p.id))]

    @app.post("/api/people", status_code=201)
    def add_person(body: PersonIn, s: Session = Depends(db.get_session)):
        p = Person(full_name=body.name.strip(), consent=body.consent)
        s.add(p)
        s.commit()
        return person_out(p)

    @app.patch("/api/people/{person_id}")
    def edit_person(person_id: int, body: PersonPatch, s: Session = Depends(db.get_session)):
        p = get_or_404(s, Person, person_id, "Person")
        if body.name is not None:
            p.full_name = body.name.strip()
        if body.consent is not None:
            p.consent = body.consent
            if not body.consent:  # opted out: the face data goes too
                p.templates.clear()
        s.commit()
        service.refresh_gallery()
        return person_out(p)

    @app.delete("/api/people/{person_id}", status_code=204)
    def delete_person(person_id: int, s: Session = Depends(db.get_session)):
        s.delete(get_or_404(s, Person, person_id, "Person"))
        s.commit()
        service.refresh_gallery()

    @app.post("/api/people/{person_id}/merge")
    def merge_person(person_id: int, body: MergeIn, s: Session = Depends(db.get_session)):
        """Two entries are the same person: move faces, courses and attendance into `into_id`."""
        src, dst = get_or_404(s, Person, person_id, "Person"), get_or_404(s, Person, body.into_id, "Person")
        if src.id == dst.id:
            raise HTTPException(422, "Choose a different person")
        for t in list(src.templates):
            t.person = dst
        for c in src.courses:
            if c not in dst.courses:
                dst.courses.append(c)
        for sg in s.scalars(select(Sighting).where(Sighting.student_id == src.id)):
            sg.student_id = dst.id
        taken = {o.lecture_id for o in s.scalars(select(Override).where(Override.student_id == dst.id))}
        for o in s.scalars(select(Override).where(Override.student_id == src.id)):
            if o.lecture_id in taken:
                s.delete(o)
            else:
                o.student_id = dst.id
        if not dst.full_name:
            dst.full_name = src.full_name
        s.flush()
        s.delete(src)
        s.commit()
        service.refresh_gallery()
        return person_out(dst)

    def check_not_someone_else(s: Session, p: Person, vectors: list[np.ndarray]) -> None:
        mean = np.mean(vectors, axis=0)
        mean /= np.linalg.norm(mean)
        for other in s.scalars(select(Person).where(Person.id != p.id)):
            if other.templates and max(float(t.vector @ mean) for t in other.templates) >= 0.6:
                raise HTTPException(409, f"This face is already saved as {other.display}. "
                                         "Name that entry on the People page, or merge the two.")

    @app.post("/api/people/{person_id}/enrol")
    def enrol_from_camera(person_id: int, s: Session = Depends(db.get_session)):
        """Look at the camera for ~3 seconds: up to 8 face samples (embedding + face picture) are kept."""
        p = get_or_404(s, Person, person_id, "Person")
        samples = live.capture(seconds=3.0, max_samples=8)
        if len(samples) < 3:
            raise HTTPException(422, "No clear face found. Face the camera from closer, in good light, and try again.")
        check_not_someone_else(s, p, [v for v, _ in samples])
        p.consent = True
        p.templates.extend(FaceTemplate(embedding=v.astype(np.float32).tobytes(), image=img, source="camera") for v, img in samples)
        s.commit()
        service.refresh_gallery()
        log(f"enrolled {p.display} from the camera: {len(samples)} samples")
        return {"saved": len(samples), "person": person_out(p)}

    @app.post("/api/people/{person_id}/photos")
    async def enrol_from_photos(person_id: int, files: list[UploadFile] = File(...), s: Session = Depends(db.get_session)):
        p = get_or_404(s, Person, person_id, "Person")
        faces, rejected = [], []
        for f in files:
            img = cv2.imdecode(np.frombuffer(await f.read(), np.uint8), cv2.IMREAD_COLOR)
            face = await asyncio.to_thread(live.photo_face, img) if img is not None else None
            if face is None or face.embedding is None:
                rejected.append(f.filename)
            else:
                faces.append(face)
        if not faces:
            raise HTTPException(422, "No face found in the photo(s)")
        check_not_someone_else(s, p, [f.embedding for f in faces])
        p.consent = True
        p.templates.extend(FaceTemplate(embedding=f.embedding.astype(np.float32).tobytes(), image=f.picture, source="photo") for f in faces)
        s.commit()
        service.refresh_gallery()
        log(f"enrolled {p.display} from {len(faces)} photo(s)")
        return {"saved": len(faces), "rejected": rejected, "person": person_out(p)}

    @app.delete("/api/people/{person_id}/faces")
    def delete_faces(person_id: int, s: Session = Depends(db.get_session)):
        p = get_or_404(s, Person, person_id, "Person")
        p.templates.clear()
        s.commit()
        service.refresh_gallery()
        return person_out(p)

    @app.get("/api/faces/{face_id}.jpg")
    def face_picture(face_id: int, s: Session = Depends(db.get_session)):
        t = get_or_404(s, FaceTemplate, face_id, "Face")
        if not t.image:
            raise HTTPException(404, "No picture for this face")
        return Response(t.image, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})

    @app.delete("/api/faces/{face_id}")
    def delete_face(face_id: int, s: Session = Depends(db.get_session)):
        """Remove one face sample, e.g. a wrong picture in an automatically saved person."""
        t = get_or_404(s, FaceTemplate, face_id, "Face")
        p = t.person
        s.delete(t)
        s.commit()
        s.refresh(p)
        service.refresh_gallery()
        return person_out(p)

    @app.get("/api/settings/auto-save")
    def auto_save_setting():
        return {"enabled": live.auto_save}

    @app.put("/api/settings/auto-save")
    def set_auto_save(body: AutoSaveIn, s: Session = Depends(db.get_session)):
        row = s.get(Setting, "auto_save") or Setting(key="auto_save", value="1")
        row.value = "1" if body.enabled else "0"
        s.add(row)
        s.commit()
        live.auto_save = body.enabled
        log(f"saving new faces automatically: {'on' if body.enabled else 'off'}")
        return {"enabled": live.auto_save}

    # ---- courses -----------------------------------------------------------------------------------------------
    @app.get("/api/courses")
    def courses(s: Session = Depends(db.get_session)):
        return [course_out(c) for c in s.scalars(select(Course).order_by(Course.code))]

    @app.post("/api/courses", status_code=201)
    def add_course(body: CourseIn, s: Session = Depends(db.get_session)):
        c = Course(code=body.code.strip(), title=body.title.strip())
        s.add(c)
        try:
            s.commit()
        except IntegrityError:
            raise HTTPException(409, f"Course {body.code} already exists")
        return course_out(c)

    @app.patch("/api/courses/{course_id}")
    def edit_course(course_id: int, body: CoursePatch, s: Session = Depends(db.get_session)):
        c = get_or_404(s, Course, course_id, "Course")
        if body.code is not None:
            c.code = body.code.strip()
        if body.title is not None:
            c.title = body.title.strip()
        try:
            s.commit()
        except IntegrityError:
            raise HTTPException(409, f"Course {body.code} already exists")
        return course_out(c)

    @app.delete("/api/courses/{course_id}", status_code=204)
    def delete_course(course_id: int, s: Session = Depends(db.get_session)):
        c = get_or_404(s, Course, course_id, "Course")
        lecture = service.live_lecture(s)
        if lecture and lecture.course_id == course_id:
            raise HTTPException(409, "This course has a class running")
        s.delete(c)
        s.commit()

    @app.post("/api/courses/{course_id}/people")
    def add_to_course(course_id: int, body: CourseMember, s: Session = Depends(db.get_session)):
        c = get_or_404(s, Course, course_id, "Course")
        p = get_or_404(s, Person, body.person_id, "Person")
        if p not in c.people:
            c.people.append(p)
            s.commit()
            service.refresh_gallery()
        return course_out(c)

    @app.delete("/api/courses/{course_id}/people/{person_id}")
    def remove_from_course(course_id: int, person_id: int, s: Session = Depends(db.get_session)):
        c = get_or_404(s, Course, course_id, "Course")
        p = get_or_404(s, Person, person_id, "Person")
        if p in c.people:
            c.people.remove(p)
            s.commit()
            service.refresh_gallery()
        return course_out(c)

    # ---- timetable -----------------------------------------------------------------------------------------------
    @app.get("/api/timetable")
    def timetable(s: Session = Depends(db.get_session)):
        now = datetime.now()
        return [service.slot_out(x, now) for x in s.scalars(select(Slot).order_by(Slot.weekday, Slot.start))]

    @app.post("/api/timetable", status_code=201)
    def add_slot(body: SlotIn, s: Session = Depends(db.get_session)):
        slot = Slot(**{**body.model_dump(), "room": body.room.strip()})
        check_slot(s, slot)
        s.add(slot)
        s.commit()
        out = service.slot_out(slot)
        service.tick()  # a slot that covers now starts at once
        return out

    @app.patch("/api/timetable/{slot_id}")
    def edit_slot(slot_id: int, body: SlotPatch, s: Session = Depends(db.get_session)):
        slot = get_or_404(s, Slot, slot_id, "Timetable entry")
        with s.no_autoflush:
            for key, value in body.model_dump(exclude_none=True).items():
                setattr(slot, key, value.strip() if isinstance(value, str) else value)
            check_slot(s, slot)
        s.commit()
        out = service.slot_out(slot)
        service.tick()
        return out

    @app.delete("/api/timetable/{slot_id}", status_code=204)
    def delete_slot(slot_id: int, s: Session = Depends(db.get_session)):
        s.delete(get_or_404(s, Slot, slot_id, "Timetable entry"))
        s.commit()

    @app.get("/api/schedule/now")
    def schedule_now(s: Session = Depends(db.get_session)):
        """The class running now (if any), the next one in the camera's room, and whether the room is unclear."""
        now = datetime.now()
        lecture = service.live_lecture(s)
        nxt = service.next_slot(s, now)
        rooms_now = {x.room or "" for x in service.slots_now(s, now)}
        return {"class": service.lecture_info(lecture) if lecture else None, "camera_room": service.camera_room,
                "choose_room": not service.camera_room and len(rooms_now) > 1,
                "next": {**service.slot_out(nxt[0], now), "starts_at": nxt[1].isoformat(timespec="minutes")} if nxt else None}

    @app.get("/api/rooms")
    def rooms(s: Session = Depends(db.get_session)):
        """Rooms in the timetable."""
        return sorted({x.room for x in s.scalars(select(Slot)) if x.room}, key=str.lower)

    @app.get("/api/settings/camera-room")
    def camera_room():
        return {"room": service.camera_room}

    @app.put("/api/settings/camera-room")
    def set_camera_room(body: CameraRoomIn, s: Session = Depends(db.get_session)):
        if service.live_lecture(s):
            raise HTTPException(409, "End the running class before changing the camera's room")
        row = s.get(Setting, "camera_room") or Setting(key="camera_room", value="")
        row.value = body.room.strip()
        s.add(row)
        s.commit()
        service.camera_room = row.value
        log(f"camera is in room {row.value or '(any)'}")
        service.tick()  # a class on now in this room starts at once
        return {"room": service.camera_room}

    @app.get("/api/import/edupage")
    def edupage_school():
        return {"school": get_setting("edupage_school", "newuu")}

    @app.post("/api/import/edupage")
    def import_edupage(body: EduPageIn, s: Session = Depends(db.get_session)):
        """Courses and the weekly timetable from the school's EduPage site (teachers are not imported)."""
        try:
            school = edupage.school_name(body.school)
            planned = edupage.plan(edupage.fetch(school))
        except edupage.EduPageError as exc:
            raise HTTPException(502, str(exc))
        if not planned["classes"]:
            raise HTTPException(422, f"No classes found in the timetable of {school}.edupage.org")
        row = s.get(Setting, "edupage_school") or Setting(key="edupage_school", value="")
        row.value = school
        s.add(row)
        s.commit()
        return service.import_timetable(planned)

    # ---- classes -----------------------------------------------------------------------------------------------
    @app.get("/api/classes")
    def classes(s: Session = Depends(db.get_session)):
        out = []
        for lec in s.scalars(select(Lecture).order_by(Lecture.starts_at.desc())):
            out.append(service.lecture_info(lec, service.counts(service.results(s, lec), lec.status == "live")))
        return out

    @app.get("/api/classes/{class_id}")
    def class_view(class_id: int, s: Session = Depends(db.get_session)):
        return service.lecture_view(s, get_or_404(s, Lecture, class_id, "Class"))

    @app.post("/api/classes/{class_id}/end")
    def end_class(class_id: int, s: Session = Depends(db.get_session)):
        lec = get_or_404(s, Lecture, class_id, "Class")
        if lec.status != "live":
            raise HTTPException(409, "This class has already ended")
        service.end(class_id)
        s.expire_all()
        return service.lecture_view(s, get_or_404(s, Lecture, class_id, "Class"))

    @app.put("/api/classes/{class_id}/attendance/{person_id}")
    def correct(class_id: int, person_id: int, body: OverrideIn, s: Session = Depends(db.get_session)):
        lec = get_or_404(s, Lecture, class_id, "Class")
        p = get_or_404(s, Person, person_id, "Person")
        if p not in lec.course.people:
            raise HTTPException(404, "This person is not in the course")
        row = s.scalars(select(Override).where(Override.lecture_id == class_id, Override.student_id == person_id)).first()
        if body.status is None:
            if row:
                s.delete(row)
        else:
            if body.status not in OVERRIDE_STATUSES:
                raise HTTPException(422, f"Status must be one of {', '.join(OVERRIDE_STATUSES)}")
            row = row or Override(lecture_id=class_id, student_id=person_id, status=body.status)
            row.status, row.note = body.status, body.note
            s.add(row)
        s.commit()
        return service.lecture_view(s, lec)

    @app.get("/api/classes/{class_id}/export.csv")
    def export_csv(class_id: int, s: Session = Depends(db.get_session)):
        lec = get_or_404(s, Lecture, class_id, "Class")
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["name", "status", "seen_at", "corrected", "note"])
        for p, r, o in service.results(s, lec):
            status = o.status if o else r.status
            w.writerow([p.display, LABELS[status], r.seen_at.strftime("%H:%M:%S") if r.seen_at else "",
                        "yes" if o else "", o.note if o else ""])
        name = f"attendance-{lec.course.code}-{lec.starts_at:%Y%m%d-%H%M}.csv"
        return Response(buf.getvalue(), media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.delete("/api/classes/{class_id}", status_code=204)
    def delete_class(class_id: int, s: Session = Depends(db.get_session)):
        lec = get_or_404(s, Lecture, class_id, "Class")
        if lec.status == "live":
            raise HTTPException(409, "End the class first")
        s.delete(lec)
        s.commit()

    app.mount("/", DashboardFiles(directory=config.WEB_DIR, html=True), name="web")
    return app
