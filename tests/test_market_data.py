import csv
import hashlib
import json
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from pergold.data_adapter import ExchangeError, LBankREST, RawArchive
from pergold.market_data import (
    DataError,
    candle_frame,
    gap_between,
    normalize_candles,
    parse_time,
    read_candles,
    to_ms,
)


def test_candles_normalize_gaps_duplicates_and_csv_identity(spot, make_bar, tmp_path: Path):
    first, third = make_bar(0), make_bar(2)
    assert normalize_candles([third, first, first], spot.duration) == [first, third]
    assert gap_between(first, third, spot.duration).missing == 1
    data = tmp_path / "new.csv"
    candle_frame([first, third], spot).to_csv(data, index=False)
    assert read_candles(data, spot) == [first, third]
    with pytest.raises(DataError, match="symbol in CSV"):
        read_candles(data, spot.model_copy(update={"symbol": "paxg_usdt"}))
    with pytest.raises(DataError, match="conflicting duplicate"):
        normalize_candles([first, replace(first, high=Decimal("101.2"))], spot.duration)
    with pytest.raises(DataError, match="invalid OHLC"):
        make_bar(0, high="90")
    with pytest.raises(DataError, match="timezone offset"):
        parse_time("2026-01-01T00:00:00")
    assert parse_time("2026-01-01T03:30:00+03:30") == first.open_time


def test_rest_history_paginates_retries_archives_and_excludes_partial(
    spot, make_bar, tmp_path: Path
):
    first = make_bar(0).open_time
    calls = []

    def handler(request):
        body = json.loads(request.content)
        calls.append(body)
        assert request.url.path == "/api/v3/market/kline"
        assert request.headers["ex-timestamp"].isdigit()
        assert "type" not in body
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "2"})
        step_ms = 60000
        start = body["startTime"] + 1
        rows = [
            {
                "timestamp": str(start + offset),
                "open": "100",
                "high": "104",
                "low": "97",
                "close": "101",
                "qty": "4",
            }
            for offset in (step_ms, 0)
        ]
        return httpx.Response(200, json={"code": 200, "data": {"list": rows}})

    pauses = []
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        api = LBankREST(RawArchive(tmp_path), client=client, pause=pauses.append)
        cutoff = first + timedelta(minutes=3, seconds=25)
        candles = api.history(spot, first, first + timedelta(minutes=4), page_size=2, now=cutoff)
    assert len(candles) == 3
    assert [candle.open_time for candle in candles] == [
        first + timedelta(minutes=i) for i in range(3)
    ]
    assert [body["startTime"] for body in calls] == [
        to_ms(first) - 1,
        to_ms(first) - 1,
        to_ms(first) + 119999,
    ]
    assert pauses[0] == 2
    raw_files = sorted(tmp_path.glob("*.csv"))
    assert len(raw_files) == 3
    with raw_files[-1].open(encoding="utf-8", newline="") as file:
        row = next(csv.DictReader(file))
    assert row["sha256"] == hashlib.sha256(row["payload"].encode()).hexdigest()


def test_linear_history_pages_backwards_without_gaps_at_unaligned_boundary(spot, make_bar):
    instrument = spot.model_copy(
        update={
            "market": "linear",
            "symbol": "GOLDUSDT",
            "price_basis": "mark",
        }
    )
    start = make_bar(0).open_time
    bounds = []

    def handler(request):
        body = json.loads(request.content)
        anchor = body["startTime"]
        bounds.append(anchor)
        assert "endTime" not in body and body["type"] == "mark"
        aligned = anchor - anchor % 60000
        items = [
            {
                "timestamp": str(aligned - 60000 * i),
                "open": "100",
                "high": "104",
                "low": "97",
                "close": "101",
                "qty": "4",
            }
            for i in range(-1, body["limit"] + 1)
        ]
        return httpx.Response(200, json={"code": 200, "data": {"list": items}})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        api = LBankREST(client=client, pause=lambda _: None)
        end = start + timedelta(minutes=5, seconds=25)
        dataset = api.history(instrument, start, end, page_size=2, now=end)
    assert bounds == [to_ms(start) + (4 - 2 * i) * 60000 + 25000 for i in range(3)]
    assert [row.open_time for row in dataset] == [start + timedelta(minutes=i) for i in range(5)]


def test_rest_public_product_shapes_and_funding_pagination(make_bar):
    start = make_bar(0).open_time
    requested = []

    def handler(request):
        name = request.url.path.rsplit("/", 1)[-1]
        body = json.loads(request.content)
        requested.append((name, body))
        if name == "symbols":
            data = {
                "list": [{"symbol": "GOLDUSDT", "baseCoin": "GOLD", "quantityPrecision": "0.01"}]
            }
        elif name == "tickers":
            assert body == {"category": "linear", "symbols": ["GOLDUSDT"]}
            data = {"list": [{"symbol": "GOLDUSDT", "ts": str(to_ms(start)), "lastPrice": "3000"}]}
        elif name == "trades":
            trade = {
                "execId": "a",
                "price": "3000",
                "size": "0.1",
                "side": "BUY",
                "ts": to_ms(start),
            }
            data = {
                "list": [
                    trade,
                    trade,
                    {**trade, "execId": ""},
                    {**trade, "execId": "", "size": "0.2"},
                ]
            }
        elif name == "depth":
            level = {"price": "3000", "quantity": "0.1"}
            data = {
                "symbol": "GOLDUSDT",
                "snapshotTime": to_ms(start),
                "bids": [level],
                "asks": [level],
            }
        else:
            index = body["pageIndex"]
            data = {
                "total": 101,
                "list": [
                    {
                        "id": index,
                        "symbol": "GOLDUSDT",
                        "capitalRate": "0.0001",
                        "fdRtTime": to_ms(start + timedelta(hours=index)),
                    }
                ],
            }
        return httpx.Response(200, json={"code": 200, "data": data})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        api = LBankREST(client=client, pause=lambda _: None)
        assert api.symbols("linear")["symbol"].tolist() == ["GOLDUSDT"]
        assert api.tickers("linear", "GOLDUSDT")["ts"].tolist() == [start]
        trades = api.trades("linear", "GOLDUSDT")
        assert trades["id"].tolist() == ["a", None, None]
        assert trades["quantity"].tolist() == [Decimal("0.1"), Decimal("0.1"), Decimal("0.2")]
        assert api.depth("linear", "GOLDUSDT")["side"].tolist() == ["bids", "asks"]
        funding = api.funding_history("GOLDUSDT", start, start + timedelta(hours=4))
    assert [event.rate for event in funding] == [Decimal("0.0001")] * 2
    assert [body["pageIndex"] for name, body in requested if name == "funding-history"] == [1, 2]


def test_rest_rejects_an_exchange_error(spot):
    def handler(_):
        return httpx.Response(200, json={"code": 40001, "message": "no symbol"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ExchangeError, match="no symbol"):
            LBankREST(client=client).latest(spot, 10)
