import csv
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pandas as pd

from .config import Instrument

UTC = timezone.utc


class DataError(ValueError):
    """Data is invalid or insufficient for the requested simulation."""


def parse_time(value: str) -> datetime:
    instant = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if instant.utcoffset() is None:
        raise DataError(f"timezone offset is required: {value!r}")
    return instant.astimezone(UTC)


def from_ms(value: str | int) -> datetime:
    return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=int(value))


def to_ms(value: datetime) -> int:
    return (value - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(milliseconds=1)


@dataclass(frozen=True)
class Candle:
    open_time: datetime
    close_time: datetime
    available_at: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal

    def __post_init__(self) -> None:
        if any(
            t.utcoffset() != timedelta(0)
            for t in (self.open_time, self.close_time, self.available_at)
        ):
            raise DataError("candle timestamps must be UTC-aware")
        if not self.open_time < self.close_time <= self.available_at:
            raise DataError("expected open_time < close_time <= available_at")
        prices = (self.open, self.high, self.low, self.close)
        if not all(p.is_finite() and p > 0 for p in prices):
            raise DataError("OHLC prices must be finite and positive")
        if self.low > min(self.open, self.close) or self.high < max(self.open, self.close):
            raise DataError("invalid OHLC price range")
        if not self.volume.is_finite() or self.volume < 0:
            raise DataError("volume must be finite and nonnegative")


@dataclass(frozen=True)
class Gap:
    start: datetime
    end: datetime
    missing: int


def gap_between(previous: Candle, current: Candle, duration: timedelta) -> Gap | None:
    elapsed = current.open_time - previous.close_time
    count, remainder = divmod(elapsed, duration)
    if elapsed < timedelta(0) or remainder:
        raise DataError(f"overlapping or unaligned candle at {current.open_time.isoformat()}")
    if not count:
        return None
    return Gap(previous.close_time, current.open_time, count)


def normalize_candles(candles: Iterable[Candle], duration: timedelta) -> list[Candle]:
    unique: dict[datetime, Candle] = {}
    for candle in candles:
        if candle.close_time - candle.open_time != duration:
            raise DataError(f"unexpected candle interval at {candle.open_time.isoformat()}")
        previous = unique.setdefault(candle.open_time, candle)
        if previous != candle:
            raise DataError(f"conflicting duplicate at {candle.open_time.isoformat()}")
    ordered = sorted(unique.values(), key=lambda candle: candle.open_time)
    for previous, current in zip(ordered, ordered[1:], strict=False):
        gap_between(previous, current, duration)
        if previous.available_at > current.available_at:
            raise DataError(f"out-of-order candle availability at {current.open_time.isoformat()}")
    return ordered


OHLCV_FIELDS = ("open", "high", "low", "close", "volume")
CSV_FIELDS = ("open_time", "close_time", "available_at", *OHLCV_FIELDS)
IDENTITY_FIELDS = ("market", "symbol", "interval", "price_basis")


def read_candles(path: Path, instrument: Instrument) -> list[Candle]:
    candles = []
    with path.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        if not set(("open_time", *OHLCV_FIELDS)) <= set(reader.fieldnames or ()):
            raise DataError("candle CSV needs open_time, open, high, low, close and volume")
        for row in reader:
            try:
                if None in row or None in row.values():
                    raise DataError("unexpected CSV column count")
                for field in IDENTITY_FIELDS:
                    if field in row and row[field] != getattr(instrument, field):
                        raise DataError(f"{field} in CSV does not match the configuration")
                open_time = parse_time(row["open_time"])
                close_time = (
                    parse_time(row["close_time"])
                    if row.get("close_time")
                    else open_time + instrument.duration
                )
                available = (
                    parse_time(row["available_at"]) if row.get("available_at") else close_time
                )
                prices = [Decimal(row[field]) for field in OHLCV_FIELDS]
                candles.append(Candle(open_time, close_time, available, *prices))
            except (ArithmeticError, ValueError) as error:
                raise DataError(f"{path.name}, line {reader.line_num}: {error}") from error
    return normalize_candles(candles, instrument.duration)


def candle_frame(candles: Iterable[Candle], instrument: Instrument) -> pd.DataFrame:
    records = [
        {**{field: getattr(candle, field) for field in CSV_FIELDS}, **instrument.model_dump()}
        for candle in candles
    ]
    frame = pd.DataFrame(records, columns=[*CSV_FIELDS, *IDENTITY_FIELDS])
    for column in CSV_FIELDS[:3]:
        frame[column] = pd.to_datetime(frame[column], utc=True)
    return frame
