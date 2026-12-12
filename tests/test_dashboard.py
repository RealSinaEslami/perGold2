import json
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen

import pytest

from pergold.config import load_config
from pergold.dashboard import create_dashboard_server
from pergold.funding import FundingEvent
from pergold.live_mark import read_mark
from pergold.paper_accounts import PaperAccountStore
from pergold.workspace import TradingWorkspace
from pergold.ws_adapter import MarketMessage


def test_dashboard_serves_saved_runs_and_assets(tmp_path: Path):
    root = tmp_path / "runs"
    run = root / "batch" / "backtest-1"
    run.mkdir(parents=True)
    (run / "run.json").write_text(
        json.dumps(
            {
                "mode": "backtest",
                "config": {
                    "instrument": {"symbol": "GOLDUSDT", "interval": "1m"},
                    "risk": {"leverage": "300"},
                },
            }
        ),
        encoding="utf-8",
    )
    (run / "metrics.json").write_text('{"ending_equity":"900"}', encoding="utf-8")
    (run / "equity.csv").write_text(
        "timestamp,equity\n2026-01-01T00:01:00Z,900\n", encoding="utf-8"
    )
    (run / "trades.csv").write_text("reason\nmargin_breach\n", encoding="utf-8")
    (run / "scenario.json").write_text('{"title":"300x","private":"ignore"}', encoding="utf-8")

    with create_dashboard_server(root, 0) as server:
        worker = Thread(target=server.serve_forever)
        worker.start()
        base = f"http://127.0.0.1:{server.server_port}"
        try:
            with urlopen(f"{base}/", timeout=3) as response:
                assert "text/html" in response.headers["Content-Type"]
                assert b'dir="rtl"' in response.read()
            with urlopen(f"{base}/dashboard.js", timeout=3) as response:
                assert b"/api/runs" in response.read()
            with urlopen(f"{base}/Vazirmatn.woff2", timeout=3) as response:
                assert (
                    response.headers["Content-Type"] == "font/woff2" and response.read(4) == b"wOF2"
                )
            with urlopen(f"{base}/api/runs", timeout=3) as response:
                runs = json.load(response)["runs"]
            assert [(item["id"], item["leverage"]) for item in runs] == [
                ("batch/backtest-1", "300")
            ]
            with urlopen(f"{base}/api/run?id=batch%2Fbacktest-1", timeout=3) as response:
                details = json.load(response)
            assert details["metrics"]["ending_equity"] == details["equity"][0]["equity"] == "900"
            assert details["trades"] == [{"reason": "margin_breach"}]
            assert details["scenario"] == {"title": "300x"}
            with pytest.raises(HTTPError) as err:
                urlopen(f"{base}/api/run?id=%2e%2e%2fother", timeout=3)
            assert err.value.code == 404
        finally:
            server.shutdown()
            worker.join()


def test_workspace_uses_closed_candles_and_replays_changed_settings_on_the_same_window(
    root: Path, tmp_path: Path, make_bar
):
    config = load_config(root / "configs" / "gold-paper-1000.yaml")
    last_closed = make_bar(25, high="102", low="99", close="101")
    forming = make_bar(26, high="101", low="97", close="98")
    now = forming.open_time + timedelta(seconds=5)
    ledger_path = tmp_path / "ledger.sqlite3"
    account = PaperAccountStore(ledger_path)
    account.create("gold-1000", config.instrument, config.risk.initial_balance, "USDT")

    class MarketStub:
        history_calls = []
        live_limits = []

        def latest(self, instrument, limit, *, now, include_open):
            assert instrument.interval == "1m"
            assert include_open and now < forming.close_time
            self.live_limits.append(limit)
            return [*(make_bar(i) for i in range(25)), last_closed, forming][-limit:]

        def history(self, instrument, start, end, *, now):
            self.history_calls.append((start, end))
            candles = []
            for index in range((end - start) // instrument.duration):
                candle = make_bar(index, close=("100", "100", "101", "101", "100")[index % 5])
                open_time = start + index * instrument.duration
                close_time = open_time + instrument.duration
                candles.append(
                    replace(
                        candle, open_time=open_time, close_time=close_time, available_at=close_time
                    )
                )
            return candles

        def funding_history(self, symbol, start, end):
            events = []
            while start < end:
                events.append(FundingEvent(start, Decimal(0)))
                start += timedelta(hours=4)
            return events

    exchange = MarketStub()
    workspace = TradingWorkspace(config, exchange, ledger_path, now=lambda: now)
    with create_dashboard_server(tmp_path, 0, workspace) as server:
        worker = Thread(target=server.serve_forever)
        worker.start()
        base = f"http://127.0.0.1:{server.server_port}"

        def fetch(path, **params):
            with urlopen(f"{base}/api/{path}?{urlencode(params)}", timeout=3) as response:
                return json.load(response)

        try:
            info = fetch("workspace")
            assert info["initial_balance"] == info["account"]["balance"] == "1000"
            live = fetch("live")
            assert live["candles"][-1]["closed"] is False
            assert live["suggestion"]["action"] == "enter"
            assert live["suggestion"]["reference"] == "101"
            assert live["suggestion"]["time"] == last_closed.close_time.isoformat()
            assert live["report"]["metrics"]["bars"] == 26 and live["position"] is None
            now += timedelta(seconds=5)
            refreshed = fetch("live")
            assert refreshed["as_of"] != live["as_of"]
            assert refreshed["candles"] == live["candles"]
            assert exchange.live_limits == [241, 5]

            baseline = fetch("backtest", hours=6)
            adjusted = fetch(
                "backtest",
                hours=6,
                end=baseline["window"]["end"],
                stop_loss="0.20",
                take_profit="0.38",
                leverage=50,
                risk="0.80",
            )
            assert baseline["window"] == adjusted["window"]
            assert exchange.history_calls == [
                (forming.open_time - timedelta(hours=6), forming.open_time)
            ]
            assert adjusted["settings"]["leverage"] == 50
            assert adjusted["report"]["metrics"]["start_balance"] == "1000"
            assert (
                baseline["report"]["metrics"]["net_pnl"] != adjusted["report"]["metrics"]["net_pnl"]
            )
            trade = adjusted["report"]["trades"][0]
            assert Decimal(trade["target"]) == Decimal("100.41")
            inverse = fetch(
                "backtest",
                interval="5m",
                direction="inverse",
                hours=6,
                end=baseline["window"]["end"],
            )
            assert inverse["cutoff"] == baseline["window"]["end"]
            assert inverse["window"]["end"] == make_bar(25).open_time.isoformat()
            assert inverse["report"]["metrics"]["bars"] == 72
            assert set(inverse["comparison"]) == {"original", "inverse"}
            assert {trade["side"] for trade in inverse["report"]["trades"]} == {"long", "short"}
            with pytest.raises(HTTPError) as err:
                fetch("backtest", leverage=501)
            assert err.value.code == 422
            assert account.get("gold-1000").revision == 0
        finally:
            server.shutdown()
            worker.join()


def test_mark_stream_uses_mark_price_instead_of_last(tmp_path: Path, make_bar):
    now = make_bar(0).close_time
    message = MarketMessage(
        "tick",
        {"s": "GOLDUSDT", "t": int(now.timestamp() * 1000), "m": "3729.31", "p": "3750"},
        now,
        now,
    )
    tick = read_mark(message, "GOLDUSDT")
    assert tick is not None and tick.price == Decimal("3729.31") and tick.quoted_at == now
    assert read_mark(message, "BTCUSDT") is None

    class MarkStub:
        def events(self):
            yield tick

    with create_dashboard_server(tmp_path, 0, mark_feed=MarkStub()) as server:
        worker = Thread(target=server.serve_forever)
        worker.start()
        try:
            with urlopen(
                f"http://127.0.0.1:{server.server_port}/api/mark-stream", timeout=3
            ) as response:
                assert "text/event-stream" in response.headers["Content-Type"]
                events = response.read().decode().splitlines()
            event = next(
                json.loads(line.removeprefix("data: "))
                for line in events
                if line.startswith("data: ")
            )
            assert event["price"] == "3729.31"
        finally:
            server.shutdown()
            worker.join()
