import asyncio
from collections.abc import Iterator
from contextlib import aclosing
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from threading import Condition, Thread

from .config import Instrument
from .data_adapter import ExchangeError
from .market_data import from_ms
from .ws_adapter import LBankWS, MarketMessage


@dataclass(frozen=True)
class MarkTick:
    price: Decimal
    quoted_at: datetime
    received_at: datetime


def read_mark(message: MarketMessage, symbol: str) -> MarkTick | None:
    data = message.data
    if (
        message.topic != "tick"
        or not isinstance(data, dict)
        or str(data.get("s", "")).casefold() != symbol.casefold()
        or data.get("m") is None
        or data.get("t") is None
    ):
        return None
    try:
        price = Decimal(data["m"])
        quoted_at = from_ms(data["t"])
    except (ArithmeticError, TypeError, ValueError):
        return None
    if not price.is_finite() or price <= 0:
        return None
    return MarkTick(price, quoted_at, message.received_at)


class LiveMarkFeed:
    """Share one public ticker subscription among local browser tabs."""

    def __init__(self, instrument: Instrument) -> None:
        self.instrument = instrument
        self._changed = Condition()
        self._closed = False
        self._latest: MarkTick | None = None
        self._worker: Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task | None = None

    def events(self) -> Iterator[MarkTick | None]:
        with self._changed:
            if self._closed:
                return
            if self._worker is None:
                self._worker = Thread(target=self._run, name="pergold-mark", daemon=True)
                self._worker.start()
        previous = None
        while True:
            with self._changed:
                updated = self._changed.wait_for(
                    lambda previous=previous: self._closed or self._latest is not previous,
                    timeout=10,
                )
                if self._closed:
                    return
                if updated:
                    previous = self._latest
            yield previous if updated else None

    def _run(self) -> None:
        try:
            asyncio.run(self._listen())
        except asyncio.CancelledError:
            pass

    async def _listen(self) -> None:
        with self._changed:
            if self._closed:
                return
            self._loop = asyncio.get_running_loop()
            self._task = asyncio.current_task()
        delay = 1
        try:
            while True:
                try:
                    stream = LBankWS(self.instrument, ("tick",), reconnects=0).messages()
                    async with aclosing(stream):
                        async for message in stream:
                            tick = read_mark(message, self.instrument.symbol)
                            if tick is None:
                                continue
                            delay = 1
                            with self._changed:
                                if self._latest is None or tick.quoted_at >= self._latest.quoted_at:
                                    self._latest = tick
                                    self._changed.notify_all()
                except (ExchangeError, ValueError):
                    pass
                await asyncio.sleep(delay)
                delay = min(delay * 2, 8)
        finally:
            with self._changed:
                self._loop = self._task = None

    def close(self) -> None:
        with self._changed:
            self._closed = True
            self._changed.notify_all()
            if self._loop is not None and self._task is not None:
                self._loop.call_soon_threadsafe(self._task.cancel)
        if self._worker is not None:
            self._worker.join(timeout=4)
