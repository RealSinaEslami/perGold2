from datetime import datetime
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import Field, model_validator

from .config import Settings

TIME_PRIORITY_EVIDENCE = "TIME-V03"


def setup_priority(*, time_match: bool, level_match: bool, price_trigger: bool) -> int | None:
    if not price_trigger:
        return None
    ranks = {
        (True, True): 1,
        (True, False): 2,
        (False, True): 3,
        (False, False): 4,
    }
    return ranks[time_match, level_match]


def minutes(clock: str) -> int:
    if clock == "24:00":
        return 1440
    fields = clock.split(":")
    if len(fields) != 2 or any(len(field) != 2 or not field.isdecimal() for field in fields):
        raise ValueError(f"invalid HH:MM clock: {clock!r}")
    hours, minute = map(int, fields)
    if hours > 23 or minute > 59:
        raise ValueError(f"invalid HH:MM clock: {clock!r}")
    return hours * 60 + minute


class GoldWindow(Settings):
    id: str
    summer: tuple[str, str]
    winter: tuple[str, str]
    grade: Literal["A", "B", "C"]

    @model_validator(mode="after")
    def check_range(self) -> "GoldWindow":
        for bounds in (self.summer, self.winter):
            if minutes(bounds[0]) >= minutes(bounds[1]):
                raise ValueError(f"window {self.id} has an empty or reversed interval")
        return self


class GoldTimeMap(Settings):
    instrument: Literal["XAUUSD"]
    source_url: str
    evidence_id: str
    broker_timezone_model: str
    update_note_fa: str
    windows: tuple[GoldWindow, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def check_overlap(self) -> "GoldTimeMap":
        if len({window.id for window in self.windows}) != len(self.windows):
            raise ValueError("duplicate window ID")
        for season in ("summer", "winter"):
            spans = sorted(tuple(map(minutes, getattr(window, season))) for window in self.windows)
            if any(left[1] > right[0] for left, right in zip(spans, spans[1:], strict=False)):
                raise ValueError(f"overlapping base windows in {season}")
        return self

    @classmethod
    def load(cls, path: Path) -> "GoldTimeMap":
        return cls.model_validate_json(path.read_bytes())

    def lookup(self, when: datetime, broker_zone: str | None = None) -> dict[str, Any]:
        if when.utcoffset() is None:
            raise ValueError("window lookup needs a timezone-aware time")
        broker_clock = when.astimezone(ZoneInfo(broker_zone or self.broker_timezone_model))
        ny_clock = when.astimezone(ZoneInfo("America/New_York"))
        summer = bool(broker_clock.dst())
        ny_early = not summer and bool(ny_clock.dst())
        minute = broker_clock.hour * 60 + broker_clock.minute
        matching = []
        for window in self.windows:
            start, end = map(minutes, window.summer if summer else window.winter)
            if ny_early and 930 <= start < 1380:
                start -= 60
                end -= 60
            if start <= minute < end:
                matching.append({"id": window.id, "grade": window.grade})
        return {
            "instrument": self.instrument,
            "source_url": self.source_url,
            "evidence_id": self.evidence_id,
            "broker_time": broker_clock.isoformat(),
            "broker_zone": broker_clock.tzinfo.key,
            "season": "summer" if summer else "winter",
            "new_york_early_shift": ny_early,
            "status": {0: "unmapped", 1: "mapped"}.get(len(matching), "overlap"),
            "windows": matching,
        }
