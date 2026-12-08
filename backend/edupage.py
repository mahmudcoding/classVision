"""Import courses and the weekly timetable from an EduPage school site (e.g. newuu.edupage.org).

EduPage's public timetable viewer loads its data as JSON:
  ttviewer.js?__func=getTTViewerData    the school's timetables (the default one is the current one)
  regulartt.js?__func=regularttGetData  subjects, classrooms, periods, days, lessons and cards
A card is one lesson placed on a day, at a start period, in a room; its lesson gives the subject,
the student groups and the length in periods. Subjects become courses; cards become timetable
entries. Teachers are not imported.

An overlap of two classes in the same room is an error in the timetable: every class involved is
discarded and listed. Classes at the same time in different rooms are normal.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, time

USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15"
DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


class EduPageError(Exception):
    pass


@dataclass
class PlannedClass:
    code: str  # course code (the subject's short code, made unique)
    title: str
    room: str
    weekday: int  # 0 = Monday
    start: time
    end: time
    groups: str  # student groups, e.g. "FME 1, FED 2"
    external_id: str

    def describe(self) -> str:
        return f"{self.code} · {DAYS[self.weekday]} {self.start:%H:%M}-{self.end:%H:%M} · room {self.room or '-'}"


def school_name(value: str) -> str:
    """'newuu', 'newuu.edupage.org' or 'https://newuu.edupage.org/timetable/' -> 'newuu'."""
    name = re.sub(r"^https?://", "", value.strip().lower()).split("/")[0].removesuffix(".edupage.org")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", name):
        raise EduPageError(f"'{value}' is not an EduPage school (like newuu or newuu.edupage.org)")
    return name


def _post(school: str, func_path: str, args: list) -> dict:
    url = f"https://{school}.edupage.org/timetable/server/{func_path}"
    body = json.dumps({"__args": args, "__gsh": "00000000"}).encode()
    req = urllib.request.Request(url, data=body, headers={"User-Agent": USER_AGENT, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read())
    except (urllib.error.URLError, TimeoutError) as exc:
        raise EduPageError(f"Could not reach {school}.edupage.org: {getattr(exc, 'reason', exc)}")
    except json.JSONDecodeError:
        raise EduPageError(f"{school}.edupage.org did not send timetable data")


def fetch(school: str, today: date | None = None) -> dict:
    """The school's current timetable, as EduPage's tables."""
    school = school_name(school)
    today = today or date.today()
    year = today.year if today.month >= 8 else today.year - 1  # school years start in autumn
    viewer = _post(school, "ttviewer.js?__func=getTTViewerData", [None, year])
    regular = (viewer.get("r") or {}).get("regular") or {}
    published = [t for t in regular.get("timetables", []) if not t.get("hidden")]
    number = regular.get("default_num") or (max(published, key=lambda t: t.get("datefrom", ""))["tt_num"] if published else None)
    if not number:
        raise EduPageError(f"{school}.edupage.org has no published timetable")
    name = next((t.get("text") for t in regular.get("timetables", []) if t.get("tt_num") == number), f"Timetable {number}")
    data = _post(school, "regulartt.js?__func=regularttGetData", [None, number])
    try:
        tables = {t["id"]: t.get("data_rows", []) for t in data["r"]["dbiAccessorRes"]["tables"]}
    except (KeyError, TypeError):
        raise EduPageError(f"{school}.edupage.org sent a timetable in an unknown format")
    return {"school": school, "name": name, "tables": tables}


def _time(text: str) -> time:
    hours, minutes = text.split(":")
    return time(int(hours), int(minutes))


def plan(raw: dict) -> dict:
    """Turn EduPage's tables into classes to import, and the ones discarded (with the reason)."""
    t = raw["tables"]
    periods = {str(p["period"]): p for p in t.get("periods", [])}
    subjects = {s["id"]: s for s in t.get("subjects", [])}
    rooms = {r["id"]: (r.get("short") or r.get("name") or "").strip() for r in t.get("classrooms", [])}
    groups = {c["id"]: (c.get("short") or c.get("name") or "").strip() for c in t.get("classes", [])}
    lessons = {l["id"]: l for l in t.get("lessons", [])}

    by_code: dict[str, list] = defaultdict(list)  # a few schools reuse one code for several subjects
    for s in sorted(subjects.values(), key=lambda s: (s.get("name") or "").strip()):
        by_code[(s.get("short") or s.get("name") or "?").strip()[:28]].append(s["id"])
    code_of = {sid: code if len(ids) == 1 else f"{code}-{i}" for code, ids in by_code.items() for i, sid in enumerate(ids, 1)}

    planned: dict[tuple, PlannedClass] = {}
    discarded: list[dict] = []
    for card in t.get("cards", []):
        lesson = lessons.get(card.get("lessonid"))
        subject = subjects.get(lesson.get("subjectid")) if lesson else None
        if subject is None:
            discarded.append({"class": f"card {card.get('id')}", "reason": "no subject"})
            continue
        try:
            first, length = int(card["period"]), int(lesson.get("durationperiods") or 1)
            start, end = _time(periods[str(first)]["starttime"]), _time(periods[str(first + length - 1)]["endtime"])
        except (KeyError, ValueError, TypeError):
            discarded.append({"class": f"{code_of[subject['id']]} (card {card.get('id')})", "reason": "no start or end time"})
            continue
        names = ", ".join(sorted(g for g in (groups.get(c) for c in lesson.get("classids", [])) if g))
        for weekday in [i for i, flag in enumerate(card.get("days", "")) if flag == "1"]:
            for room in [rooms[r] for r in card.get("classroomids", []) if r in rooms] or [""]:
                key = (code_of[subject["id"]], room, weekday, start, end)
                if key in planned:  # the same class listed twice (e.g. once per group): one entry
                    merged = sorted((set(planned[key].groups.split(", ")) | set(names.split(", "))) - {""})
                    planned[key].groups = ", ".join(merged)
                    continue
                planned[key] = PlannedClass(code=key[0], title=(subject.get("name") or key[0]).strip(), room=room,
                                            weekday=weekday, start=start, end=end, groups=names,
                                            external_id=f"{card.get('id')}:{weekday}:{room}")

    classes = list(planned.values())
    clashing = set()
    by_room_day: dict[tuple, list] = defaultdict(list)
    for i, c in enumerate(classes):
        if c.room:  # a class without a room cannot clash with a room
            by_room_day[(c.room, c.weekday)].append(i)
    for indexes in by_room_day.values():
        for a in indexes:
            for b in indexes:
                if a < b and classes[a].start < classes[b].end and classes[b].start < classes[a].end:
                    clashing.update((a, b))
    for i in sorted(clashing):
        discarded.append({"class": classes[i].describe(), "reason": "overlaps another class in the same room"})
    kept = [c for i, c in enumerate(classes) if i not in clashing]
    kept.sort(key=lambda c: (c.weekday, c.start, c.room))
    return {"school": raw.get("school", ""), "name": raw.get("name", ""), "classes": kept, "discarded": discarded}
