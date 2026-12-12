import csv
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from .config import FundingSettings, Instrument
from .market_data import UTC, Candle, DataError, parse_time


@dataclass(frozen=True)
class FundingEvent:
    timestamp: datetime
    rate: Decimal
    mark_price: Decimal | None = None

    def __post_init__(self) -> None:
        if self.timestamp.utcoffset() != timedelta(0) or not self.rate.is_finite():
            raise DataError("funding event needs a UTC timestamp and finite rate")
        if self.mark_price is not None and (
            not self.mark_price.is_finite() or self.mark_price <= 0
        ):
            raise DataError("funding mark price must be positive and finite")


def read_funding(path: Path, symbol: str) -> list[FundingEvent]:
    result = []
    with path.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        if not {"timestamp", "rate"} <= set(reader.fieldnames or ()):
            raise DataError("funding CSV needs timestamp and rate")
        for row in reader:
            try:
                if None in row or None in row.values():
                    raise DataError("unexpected CSV column count")
                if "symbol" in row and row["symbol"] != symbol:
                    raise DataError("funding symbol does not match the configuration")
                price = Decimal(row["mark_price"]) if row.get("mark_price") else None
                result.append(
                    FundingEvent(parse_time(row["timestamp"]), Decimal(row["rate"]), price)
                )
            except (ArithmeticError, ValueError) as error:
                raise DataError(f"{path.name}, line {reader.line_num}: {error}") from error
    return result


class FundingBook:
    def __init__(
        self, settings: FundingSettings, instrument: Instrument, events: list[FundingEvent]
    ) -> None:
        self.settings = settings
        self.instrument = instrument
        self.events: dict[datetime, FundingEvent] = {}
        self.anchor = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(
            minutes=settings.utc_offset_minutes
        )
        self.interval = timedelta(minutes=settings.interval_minutes or 0)
        if settings.mode == "required":
            if self.interval % instrument.duration:
                raise DataError("candle interval must divide the funding interval")
            for event in events:
                self.add(event)

    def add(self, event: FundingEvent) -> None:
        if (event.timestamp - self.anchor) % self.interval:
            raise DataError(
                f"funding event is outside the configured schedule at {event.timestamp}"
            )
        if self.events.setdefault(event.timestamp, event) != event:
            raise DataError(f"conflicting funding events at {event.timestamp}")

    def is_due(self, candle: Candle) -> bool:
        if self.settings.mode == "ignore":
            return False
        offset = (candle.open_time - self.anchor) % self.interval
        if not offset:
            return True
        if candle.open_time + self.interval - offset < candle.close_time:
            raise DataError("a funding settlement falls inside a candle")
        return False

    def settlement(self, candle: Candle) -> tuple[Decimal, Decimal] | None:
        if not self.is_due(candle):
            return None
        event = self.events.get(candle.open_time)
        if event is None:
            raise DataError(f"missing funding rate at {candle.open_time.isoformat()}")
        if event.mark_price is not None:
            return event.rate, event.mark_price
        if self.instrument.price_basis == "mark" or self.settings.allow_open_proxy:
            return event.rate, candle.open
        raise DataError(f"missing funding mark price at {candle.open_time.isoformat()}")
