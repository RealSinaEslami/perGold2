import asyncio
import json
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import uuid4

from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from .config import Instrument
from .data_adapter import ExchangeError, RawArchive
from .logging_utils import EventLog
from .market_data import UTC, Candle, from_ms, to_ms

PUBLIC_WS = "wss://openapi.lbank.com/wss/openapi/public"
WS_INTERVALS = {"1m", "5m", "15m", "1h", "4h", "1d"}
Topic = Literal["kline", "trade", "depth", "tick"]


@dataclass(frozen=True)
class MarketMessage:
    topic: Topic
    data: dict[str, Any] | list[Any]
    exchange_time: datetime | None
    received_at: datetime


def subscription(instrument: Instrument, topics: tuple[Topic, ...]) -> dict[str, Any]:
    if instrument.market == "reference" or not topics:
        raise ValueError("WS requires a public instrument and at least one topic")
    if "kline" in topics and (
        instrument.price_basis != "last" or instrument.interval not in WS_INTERVALS
    ):
        raise ValueError(
            "V3 WS kline requires last price and one of " + ", ".join(sorted(WS_INTERVALS))
        )
    requested = []
    for topic in dict.fromkeys(topics):
        parameters: dict[str, Any] = {"pairs": [instrument.symbol]}
        if topic == "depth":
            parameters["l"] = 25
        if topic == "kline":
            parameters["pd"] = instrument.interval
        requested.append({"t": topic, "ch": instrument.market, "p": parameters})
    return {"op": "sub", "ts": to_ms(datetime.now(UTC)), "tid": uuid4().hex, "tps": requested}


def closed_candle(message: MarketMessage, instrument: Instrument) -> Candle | None:
    data = message.data
    if message.topic != "kline" or not isinstance(data, dict) or data.get("f") is not True:
        return None
    period = str(data["pd"]).replace("min", "m")
    if data["s"].casefold() != instrument.symbol.casefold() or period != instrument.interval:
        return None
    opened = from_ms(data["t"])
    closed = opened + instrument.duration
    if message.received_at < closed:
        raise ExchangeError("closed WS candle arrived before its expected closing time")
    return Candle(
        opened,
        closed,
        message.received_at,
        Decimal(data["o"]),
        Decimal(data["h"]),
        Decimal(data["l"]),
        Decimal(data["c"]),
        Decimal(data["v"]),
    )


class LBankWS:
    def __init__(
        self,
        instrument: Instrument,
        topics: tuple[Topic, ...] = ("kline", "trade", "depth"),
        *,
        archive: RawArchive | None = None,
        log: EventLog | None = None,
        heartbeat_seconds: float = 20,
        reconnects: int = 4,
    ) -> None:
        subscription(instrument, topics)
        if heartbeat_seconds <= 0 or reconnects < 0:
            raise ValueError("invalid heartbeat or reconnect settings")
        self.instrument = instrument
        self.topics = topics
        self.archive = archive
        self.log = log or EventLog()
        self.heartbeat = heartbeat_seconds
        self.reconnects = reconnects

    async def messages(self) -> AsyncIterator[MarketMessage]:
        for attempt in range(self.reconnects + 1):
            try:
                async with connect(
                    PUBLIC_WS,
                    open_timeout=10,
                    close_timeout=3,
                    ping_interval=20,
                    max_queue=64,
                ) as socket:
                    req = subscription(self.instrument, self.topics)
                    await socket.send(json.dumps(req))
                    next_ping = time.monotonic() + self.heartbeat
                    pong_deadline: float | None = None
                    ping_timestamp: int | None = None
                    while True:
                        now = time.monotonic()
                        if pong_deadline is not None and now >= pong_deadline:
                            raise TimeoutError("public application heartbeat timed out")
                        if ping_timestamp is None and now >= next_ping:
                            ping_timestamp = to_ms(datetime.now(UTC))
                            await socket.send(json.dumps({"op": "ping", "ts": ping_timestamp}))
                            pong_deadline = now + self.heartbeat
                        deadline = pong_deadline if pong_deadline is not None else next_ping
                        try:
                            raw = await asyncio.wait_for(socket.recv(), max(0.001, deadline - now))
                        except asyncio.TimeoutError:
                            continue
                        received = datetime.now(UTC)
                        payload = raw if isinstance(raw, str) else raw.decode("utf-8")
                        if self.archive is not None:
                            self.archive.save(PUBLIC_WS, req, "ws", payload, received)
                        event = json.loads(payload)
                        if not isinstance(event, dict):
                            raise ExchangeError("unexpected WS message")
                        if event.get("op") == "pong" and event.get("ts") == ping_timestamp:
                            next_ping = now + self.heartbeat
                            ping_timestamp = pong_deadline = None
                            continue
                        message = self._decode(event, received)
                        if message is not None:
                            yield message
            except (OSError, TimeoutError, WebSocketException) as error:
                if attempt == self.reconnects:
                    raise ExchangeError(
                        f"public WS exhausted reconnects: {type(error).__name__}"
                    ) from error
                self.log.emit("ws_reconnect", attempt=attempt + 1, reason=type(error).__name__)
                await asyncio.sleep(min(2**attempt, 8))

    def _decode(self, event: dict[str, Any], received: datetime) -> MarketMessage | None:
        data = event.get("data")
        if (
            event.get("isSubResponse")
            or event.get("op") == "sub"
            or (isinstance(data, dict) and data.get("op") == "sub")
        ):
            if isinstance(data, dict) and str(data.get("code")) != "200":
                raise ExchangeError(f"public WS subscription failed: {data.get('message')}")
            return None
        topic = event.get("tps")
        if not isinstance(topic, dict) or not isinstance(data, (dict, list)):
            return None
        kind = topic.get("t")
        if kind not in self.topics or topic.get("ch") != self.instrument.market:
            return None
        server_time = from_ms(event["ts"]) if event.get("ts") is not None else None
        return MarketMessage(kind, data, server_time, received)
