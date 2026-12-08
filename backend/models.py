"""Tables. A face is kept as its 512-number embedding plus a small picture of the face (for naming people)."""

from __future__ import annotations

import uuid
from datetime import datetime, time

import numpy as np
from sqlalchemy import Boolean, Column, DateTime, Float, ForeignKey, Integer, LargeBinary, String, Table, Time, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base

enrollments = Table(
    "enrollments",
    Base.metadata,
    Column("course_id", ForeignKey("courses.id", ondelete="CASCADE"), primary_key=True),
    Column("student_id", ForeignKey("students.id", ondelete="CASCADE"), primary_key=True),
)


class Person(Base):
    """Someone the camera can recognise. Saved automatically (unnamed) or added by hand."""

    __tablename__ = "students"  # the table keeps its first name
    id: Mapped[int] = mapped_column(primary_key=True)
    ref: Mapped[str] = mapped_column("student_no", String(32), unique=True, default=lambda: uuid.uuid4().hex[:12])  # internal key
    full_name: Mapped[str] = mapped_column(String(120), default="")  # "" until named
    consent: Mapped[bool] = mapped_column(Boolean, default=True)  # False = never recognise
    auto: Mapped[bool | None] = mapped_column(Boolean, default=False, nullable=True)  # saved automatically from the camera
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    templates: Mapped[list["FaceTemplate"]] = relationship(back_populates="person", cascade="all, delete-orphan", passive_deletes=True)
    courses: Mapped[list["Course"]] = relationship(secondary=enrollments, back_populates="people")

    @property
    def display(self) -> str:
        return self.full_name or f"Person {self.id}"


class FaceTemplate(Base):
    __tablename__ = "face_templates"
    id: Mapped[int] = mapped_column(primary_key=True)
    student_id: Mapped[int] = mapped_column(ForeignKey("students.id", ondelete="CASCADE"), index=True)  # the person
    embedding: Mapped[bytes] = mapped_column(LargeBinary)  # 512 float32
    image: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)  # small JPEG of the face
    source: Mapped[str] = mapped_column(String(16))  # camera | photo | auto
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    person: Mapped[Person] = relationship(back_populates="templates")

    @property
    def vector(self) -> np.ndarray:
        return np.frombuffer(self.embedding, dtype=np.float32)


class Course(Base):
    __tablename__ = "courses"
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True)
    title: Mapped[str] = mapped_column(String(160))
    people: Mapped[list[Person]] = relationship(secondary=enrollments, back_populates="courses", order_by=Person.full_name)
    slots: Mapped[list["Slot"]] = relationship(back_populates="course", cascade="all, delete-orphan", passive_deletes=True)


class Slot(Base):
    """One weekly timetable entry: this course, in this room, on this weekday, at these times."""

    __tablename__ = "timetable"
    id: Mapped[int] = mapped_column(primary_key=True)
    course_id: Mapped[int] = mapped_column(ForeignKey("courses.id", ondelete="CASCADE"), index=True)
    room: Mapped[str] = mapped_column(String(40), default="")
    weekday: Mapped[int] = mapped_column(Integer)  # 0 = Monday ... 6 = Sunday
    start: Mapped[time] = mapped_column(Time)
    end: Mapped[time] = mapped_column(Time)
    late_after_min: Mapped[float] = mapped_column(Float, default=10)  # (no longer used)
    left_early_min: Mapped[float] = mapped_column(Float, default=10)  # (no longer used)
    check_interval_s: Mapped[int] = mapped_column(Integer, default=60)  # (no longer used)
    groups: Mapped[str | None] = mapped_column(String(300), nullable=True)  # student groups, e.g. "FME 1, FED 2"
    source: Mapped[str | None] = mapped_column(String(20), nullable=True)  # "edupage" when imported
    external_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    course: Mapped[Course] = relationship(back_populates="slots")


class Lecture(Base):
    """One class: a timetable slot on one date. (Called a class in the app; `class` is taken in Python.)"""

    __tablename__ = "lectures"
    id: Mapped[int] = mapped_column(primary_key=True)
    course_id: Mapped[int] = mapped_column(ForeignKey("courses.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(160))
    room: Mapped[str | None] = mapped_column(String(40), nullable=True)
    slot_id: Mapped[int | None] = mapped_column(ForeignKey("timetable.id", ondelete="SET NULL"), nullable=True)
    starts_at: Mapped[datetime] = mapped_column(DateTime)  # scheduled start
    ends_at: Mapped[datetime] = mapped_column(DateTime)  # planned end
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # actual end
    observed_from: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # when the camera started watching
    status: Mapped[str] = mapped_column(String(16), default="live")  # live | ended
    check_interval_s: Mapped[int] = mapped_column(Integer, default=60)
    late_after_min: Mapped[float] = mapped_column(Float, default=10)
    left_early_min: Mapped[float] = mapped_column(Float, default=10)
    course: Mapped[Course] = relationship()


class Check(Base):
    """One seat check: who was recognised since the previous check."""

    __tablename__ = "checks"
    id: Mapped[int] = mapped_column(primary_key=True)
    lecture_id: Mapped[int] = mapped_column(ForeignKey("lectures.id", ondelete="CASCADE"), index=True)
    ts: Mapped[datetime] = mapped_column(DateTime)
    faces: Mapped[int] = mapped_column(Integer, default=0)
    recognised: Mapped[int] = mapped_column(Integer, default=0)


class Sighting(Base):
    """A person recognised during one check window: first and last moment seen in it."""

    __tablename__ = "sightings"
    id: Mapped[int] = mapped_column(primary_key=True)
    check_id: Mapped[int] = mapped_column(ForeignKey("checks.id", ondelete="CASCADE"), index=True)
    lecture_id: Mapped[int] = mapped_column(ForeignKey("lectures.id", ondelete="CASCADE"), index=True)
    student_id: Mapped[int] = mapped_column(ForeignKey("students.id", ondelete="CASCADE"), index=True)
    first_seen: Mapped[datetime] = mapped_column(DateTime)
    last_seen: Mapped[datetime] = mapped_column(DateTime)
    score: Mapped[float] = mapped_column(Float)


class Override(Base):
    """A manual correction of one person's status in one class."""

    __tablename__ = "overrides"
    __table_args__ = (UniqueConstraint("lecture_id", "student_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    lecture_id: Mapped[int] = mapped_column(ForeignKey("lectures.id", ondelete="CASCADE"), index=True)
    student_id: Mapped[int] = mapped_column(ForeignKey("students.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String(24))
    note: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(String(500))
