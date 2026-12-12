import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from .market_data import UTC


def json_text(value: Any) -> str:
    return json.dumps(value, default=str, ensure_ascii=False, allow_nan=False)


def write_json(path: Path, value: Any) -> None:
    with path.open("x", encoding="utf-8", newline="\n") as file:
        file.write(json.dumps(value, indent=2, default=str, ensure_ascii=False, allow_nan=False))
        file.write("\n")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class EventLog:
    def __init__(
        self, path: Path | None = None, strategy: str = "", evidence_ids: tuple[str, ...] = ()
    ) -> None:
        self.path = path
        self.strategy = strategy
        self.evidence_ids = evidence_ids

    def emit(self, event: str, event_time: datetime | None = None, **details: Any) -> None:
        if self.path is None:
            return
        row = {
            "event": event,
            "event_time": (event_time or datetime.now(UTC)).isoformat(),
            "strategy": self.strategy,
            "evidence_ids": self.evidence_ids,
            **details,
        }
        with self.path.open("a", encoding="utf-8", newline="\n") as file:
            file.write(json_text(row) + "\n")
