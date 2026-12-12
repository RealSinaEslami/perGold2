import asyncio
import json
from contextlib import aclosing
from dataclasses import replace
from datetime import timedelta

import pytest

from pergold.data_adapter import ExchangeError
from pergold.market_data import to_ms
from pergold.ws_adapter import LBankWS, MarketMessage, closed_candle, subscription


def test_ws_subscription_closed_candles_and_nested_ack(spot, make_bar):
    specs = subscription(spot, ("kline", "depth", "trade"))["tps"]
    assert [topic["t"] for topic in specs] == ["kline", "depth", "trade"]
    assert specs[0]["p"] == {"pairs": ["xaut_usdt"], "pd": "1m"}
    assert specs[1]["p"]["l"] == 25
    sample = make_bar(0)
    row = {
        "s": spot.symbol,
        "pd": "1min",
        "t": to_ms(sample.open_time),
        "o": "100",
        "h": "101",
        "l": "99",
        "c": "100",
        "v": "1",
        "f": True,
    }
    message = MarketMessage("kline", row, sample.close_time, sample.close_time)
    assert closed_candle(message, spot) == sample
    assert closed_candle(replace(message, data={**row, "f": False}), spot) is None
    assert closed_candle(replace(message, data={**row, "s": "other"}), spot) is None
    with pytest.raises(ExchangeError, match="before its expected"):
        closed_candle(
            replace(message, received_at=sample.close_time - timedelta(milliseconds=1)), spot
        )
    ws = LBankWS(spot)
    topic = {"ch": "spot", "t": "kline"}
    assert ws._decode({"tps": topic, "data": {"op": "sub", "code": 200}}, sample.close_time) is None
    with pytest.raises(ExchangeError, match="invalid interval"):
        ws._decode(
            {"tps": topic, "data": {"op": "sub", "code": 40001, "message": "invalid interval"}},
            sample.close_time,
        )


def test_ws_reconnects_and_answers_with_application_heartbeat(monkeypatch, spot):
    connections = []
    sent = []

    class Socket:
        def __init__(self):
            self.first = not connections
            connections.append(self)
            self.pending = asyncio.Queue()

        async def __aenter__(self):
            if self.first:
                raise OSError("down")
            return self

        async def __aexit__(self, *_):
            pass

        async def send(self, value):
            request = json.loads(value)
            sent.append(request)
            if request["op"] == "ping":
                await self.pending.put(json.dumps({"op": "pong", "ts": request["ts"]}))
                await self.pending.put(
                    json.dumps(
                        {
                            "tps": {"t": "trade", "ch": "spot"},
                            "data": {"s": spot.symbol, "x": []},
                        }
                    )
                )

        async def recv(self):
            return await self.pending.get()

    monkeypatch.setattr("pergold.ws_adapter.connect", lambda *_, **__: Socket())
    asyncio_sleep = asyncio.sleep

    async def skip_backoff(_: float):
        await asyncio_sleep(0)

    monkeypatch.setattr("pergold.ws_adapter.asyncio.sleep", skip_backoff)

    async def collect():
        adapter = LBankWS(spot, ("trade",), heartbeat_seconds=0.01, reconnects=1)
        async with aclosing(adapter.messages()) as messages:
            return await asyncio.wait_for(anext(messages), 1)

    assert asyncio.run(collect()).topic == "trade"
    assert len(connections) == 2
    assert [request["op"] for request in sent] == ["sub", "ping"]
