"""The attendance rule: whoever of the course is recognised at least once during the class is present.

Pure functions, no database, so the rule is easy to test and explain.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

LABELS = {
    "present": "Present",
    "absent": "Absent",
    "excused": "Excused",
    "not_seen": "Not seen yet",
}
OVERRIDE_STATUSES = ("present", "absent", "excused")


@dataclass
class Result:
    status: str  # present | absent
    seen_at: datetime | None = None  # first time recognised during the class
    live: str | None = None  # while the class runs: present | not_seen


def evaluate(first_seen: datetime | None, live: bool) -> Result:
    """first_seen: when the person was first recognised during the class, or None."""
    if first_seen is None:
        return Result(status="absent", live="not_seen" if live else None)
    return Result(status="present", seen_at=first_seen, live="present" if live else None)
