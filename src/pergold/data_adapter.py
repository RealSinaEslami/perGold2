import csv
import hashlib
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Lock
from typing import Any
from uuid import uuid4

import httpx
import pandas as pd

from .config import Instrument, PublicMarket
from .funding import FundingEvent
from .logging_utils import json_text
from .market_data import UTC, Candle, DataError, from_ms, normalize_candles, to_ms

PUBLIC_REST = "https://openapi.lbank.com"


class ExchangeError(ValueError):
    """Public market endpoint failed or returned an unexpected response."""


class RawArchive:
    """Preserve each original response inside a separate immutable CSV record."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.mkdir(parents=True, exist_ok=True)

    def save(
        self,
        endpoint: str,
        request: dict[str, Any],
        status: str,
        payload: str,
        received_at: datetime,
    ) -> None:
        name = f"{received_at:%Y%m%dT%H%M%S%f}-{uuid4().hex[:12]}.csv"
        row = (
            received_at.isoformat(),
            endpoint,
            json_text(request),
            status,
            hashlib.sha256(payload.encode("utf-8")).hexdigest(),
            payload,
        )
        with (self.path / name).open("x", encoding="utf-8", newline="") as file:
            writer = csv.writer(file)
            writer.writerow(("received_at", "endpoint", "request", "status", "sha256", "payload"))
            writer.writerow(row)


class LBankREST:
    def __init__(
        self,
        archive: RawArchive | None = None,
        *,
        client: httpx.Client | None = None,
        pause: Callable[[float], None] = time.sleep,
        attempts: int = 3,
        timeout: float = 12,
    ) -> None:
        if attempts < 1:
            raise ValueError("attempts must be at least one")
        self.archive = archive
        self.client = client if client is not None else httpx.Client(timeout=timeout)
        self.owns_client = client is None
        self.pause = pause
        self.attempts = attempts
        self.last_request = float("-inf")
        self.rate_lock = Lock()

    def __enter__(self) -> "LBankREST":
        return self

    def __exit__(self, *_: object) -> None:
        if self.owns_client:
            self.client.close()

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        for attempt in range(self.attempts):
            with self.rate_lock:
                elapsed = time.monotonic() - self.last_request
                if elapsed < 0.1:
                    self.pause(0.1 - elapsed)
                self.last_request = time.monotonic()
            try:
                response = self.client.post(
                    PUBLIC_REST + path, json=body, headers={"ex-timestamp": str(time.time_ns())}
                )
            except httpx.TransportError as error:
                if attempt + 1 == self.attempts:
                    raise ExchangeError(f"{path}: {type(error).__name__}") from error
                self.pause(2**attempt)
                continue
            if self.archive is not None:
                self.archive.save(
                    path, body, str(response.status_code), response.text, datetime.now(UTC)
                )

            if response.status_code in {429, 500, 502, 503, 504} and attempt + 1 < self.attempts:
                retry_after = response.headers.get("Retry-After", "")
                delay = int(retry_after) if retry_after.isdecimal() else 0
                self.pause(max(delay, 2**attempt))
                continue
            if not response.is_success:
                raise ExchangeError(f"{path}: HTTP {response.status_code}")
            try:
                envelope = response.json()
            except ValueError as error:
                raise ExchangeError(f"{path}: invalid JSON response") from error
            if not isinstance(envelope, dict):
                raise ExchangeError(f"{path}: expected an object response")
            code = envelope.get("code")
            if str(code) == "429" and attempt + 1 < self.attempts:
                self.pause(2**attempt)
                continue
            if str(code) != "200":
                raise ExchangeError(f"{path}: exchange code {code}: {envelope.get('message')}")
            if not isinstance(envelope.get("data"), dict):
                raise ExchangeError(f"{path}: expected an object in data")
            return envelope["data"]
        raise ExchangeError(f"{path}: request attempts exhausted")

    @staticmethod
    def _rows(data: dict[str, Any], endpoint: str) -> list[dict[str, Any]]:
        rows = data.get("list")
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ExchangeError(f"{endpoint}: expected a list of records")
        return rows

    def symbols(self, market: PublicMarket, symbol: str | None = None) -> pd.DataFrame:
        path = "/api/v3/market/symbols"
        body = {"category": market}
        if symbol is not None:
            body["symbol"] = symbol
        return pd.DataFrame(self._rows(self._post(path, body), path))

    def tickers(self, market: PublicMarket, symbol: str) -> pd.DataFrame:
        path = "/api/v3/market/tickers"
        rows = self._rows(self._post(path, {"category": market, "symbols": [symbol]}), path)
        if any(row["symbol"].casefold() != symbol.casefold() for row in rows):
            raise ExchangeError("ticker response symbol does not match the request")
        frame = pd.DataFrame(rows)
        if not frame.empty:
            frame["ts"] = pd.to_datetime(frame["ts"].astype("int64"), unit="ms", utc=True)
            if "nextFundingRateTime" in frame:
                times = pd.to_numeric(frame["nextFundingRateTime"], errors="coerce")
                frame["nextFundingRateTime"] = pd.to_datetime(
                    times.where(times > 0), unit="ms", utc=True
                )
        return frame

    def trades(self, market: PublicMarket, symbol: str, limit: int = 100) -> pd.DataFrame:
        if not 1 <= limit <= 100:
            raise ValueError("trades limit must be between 1 and 100")
        path = "/api/v3/market/trades"
        request = {"category": market, "symbol": symbol, "limit": limit}
        records: list[dict[str, Any]] = []
        seen: dict[str, dict[str, Any]] = {}
        for item in self._rows(self._post(path, request), path):
            trade_id = item.get("execId")
            row = {
                "id": str(trade_id) if trade_id not in ("", None) else None,
                "timestamp": from_ms(item["ts"]),
                "price": Decimal(item["price"]),
                "quantity": Decimal(item["size"]),
                "side": item["side"],
            }
            if row["id"] is not None:
                previous = seen.get(row["id"])
                if previous is not None:
                    if previous != row:
                        raise DataError(f"conflicting duplicate trade {row['id']}")
                    continue
                seen[row["id"]] = row
            records.append(row)
        frame = pd.DataFrame(records, columns=["id", "timestamp", "price", "quantity", "side"])
        frame["timestamp"] = pd.to_datetime(frame["timestamp"], utc=True)
        return frame.sort_values("timestamp", kind="stable", ignore_index=True)

    def depth(self, market: PublicMarket, symbol: str, levels: int = 5) -> pd.DataFrame:
        if not 1 <= levels <= 200:
            raise ValueError("depth must be between 1 and 200")
        path = "/api/v3/market/depth"
        body = {"category": market, "symbol": symbol, "depth": levels}
        data = self._post(path, body)
        if data["symbol"].casefold() != symbol.casefold():
            raise ExchangeError("order book response symbol does not match the request")
        rows = [
            (
                from_ms(data["snapshotTime"]),
                side,
                level,
                Decimal(row["price"]),
                Decimal(row["quantity"]),
            )
            for side in ("bids", "asks")
            for level, row in enumerate(data[side], 1)
        ]
        frame = pd.DataFrame(rows, columns=["timestamp", "side", "level", "price", "quantity"])
        frame["timestamp"] = pd.to_datetime(frame["timestamp"], utc=True)
        return frame

    def _candles(
        self,
        instrument: Instrument,
        limit: int,
        *,
        bounds: dict[str, int] | None = None,
    ) -> list[Candle]:
        if instrument.market == "reference" or (
            instrument.market == "linear" and instrument.price_basis == "last"
        ):
            raise ValueError("V3 REST uses spot last prices or linear mark/index candles")
        path = "/api/v3/market/kline"
        body: dict[str, Any] = {
            "category": instrument.market,
            "symbol": instrument.symbol,
            "interval": instrument.interval,
            "limit": limit,
            **(bounds or {}),
        }
        if instrument.market == "linear":
            body["type"] = instrument.price_basis
        result = []
        for row in self._rows(self._post(path, body), path):
            opened = from_ms(row["timestamp"])
            closed = opened + instrument.duration
            result.append(
                Candle(
                    opened,
                    closed,
                    closed,
                    Decimal(row["open"]),
                    Decimal(row["high"]),
                    Decimal(row["low"]),
                    Decimal(row["close"]),
                    Decimal(row["qty"]),
                )
            )
        return result

    def history(
        self,
        instrument: Instrument,
        start: datetime,
        end: datetime,
        *,
        page_size: int = 1000,
        now: datetime | None = None,
    ) -> list[Candle]:
        if not 1 <= page_size <= 1000:
            raise ValueError("kline page size must be between 1 and 1000")
        if start.utcoffset() is None or end.utcoffset() is None or start >= end:
            raise ValueError("history requires timezone-aware start < end")
        cutoff = min(end, now or datetime.now(UTC))
        collected = []
        duration = instrument.duration
        if instrument.market == "linear":
            # A lone startTime pages backward and also reaches older futures history.
            anchor = cutoff - duration
            while anchor >= start:
                requested = min(page_size, (anchor - start) // duration + 1)
                previous = anchor - duration * requested
                rows = self._candles(instrument, requested, bounds={"startTime": to_ms(anchor)})
                collected.extend(
                    row
                    for row in rows
                    if start <= row.open_time <= anchor and previous < row.open_time
                )
                anchor = previous
        else:
            page = start
            while page < cutoff:
                page_end = min(page + duration * page_size, cutoff)
                if to_ms(page_end) <= to_ms(page):
                    break
                count, remainder = divmod(page_end - page, duration)
                requested = count + 1 if remainder else count
                # The spot API excludes the supplied start timestamp.
                bounds = {"startTime": to_ms(page) - 1, "endTime": to_ms(page_end)}
                rows = self._candles(instrument, requested, bounds=bounds)
                collected.extend(
                    row
                    for row in rows
                    if page <= row.open_time < page_end and row.close_time <= cutoff
                )
                page = page_end
        return normalize_candles(collected, instrument.duration)

    def latest(
        self,
        instrument: Instrument,
        limit: int,
        *,
        now: datetime | None = None,
        include_open: bool = False,
    ) -> list[Candle]:
        if not 1 <= limit <= 999:
            raise ValueError("latest candle limit must be between 1 and 999")
        cutoff = now or datetime.now(UTC)
        rows = self._candles(instrument, limit + 1)
        return normalize_candles(
            (row for row in rows if (row.open_time if include_open else row.close_time) <= cutoff),
            instrument.duration,
        )[-limit:]

    def funding_history(self, symbol: str, start: datetime, end: datetime) -> list[FundingEvent]:
        if start.utcoffset() is None or end.utcoffset() is None or start >= end:
            raise ValueError("funding history requires timezone-aware start < end")
        path = "/api/v3/market/funding-history"
        events: dict[datetime, FundingEvent] = {}
        cursor = start
        while cursor < end:
            stop = min(cursor + timedelta(days=90), end)
            if to_ms(stop) <= to_ms(cursor):
                break
            page = 1
            seen_pages: set[tuple[str, ...]] = set()
            while True:
                body = {
                    "symbol": symbol,
                    "startTimeMs": to_ms(cursor),
                    "endTimeMs": to_ms(stop) - 1,
                    "pageIndex": page,
                    "size": 100,
                }
                data = self._post(path, body)
                rows = self._rows(data, path)
                if not rows:
                    break
                fingerprint = tuple(str(row["id"]) for row in rows)
                if fingerprint in seen_pages:
                    raise ExchangeError("exchange returned the same funding page twice")
                seen_pages.add(fingerprint)
                for row in rows:
                    if row["symbol"].casefold() != symbol.casefold():
                        raise ExchangeError("funding response symbol does not match request")
                    timestamp = from_ms(row["fdRtTime"])
                    if cursor <= timestamp < stop:
                        event = FundingEvent(timestamp, Decimal(row["capitalRate"]))
                        if events.setdefault(timestamp, event) != event:
                            raise DataError(f"conflicting funding rates at {timestamp}")
                if page * 100 >= int(data["total"]):
                    break
                page += 1
            cursor = stop
        return sorted(events.values(), key=lambda event: event.timestamp)
