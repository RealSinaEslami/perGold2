import asyncio
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import numpy as np
import pytest

from pergold.backtester import Simulation, run_backtest
from pergold.config import FundingSettings, Instrument, RiskSettings, RunConfig, load_config
from pergold.funding import FundingBook, FundingEvent
from pergold.market_data import DataError, read_candles
from pergold.neural_signal import FEATURES, NeuralCrossover, NeuralModel
from pergold.paper_trader import live_paper, replay
from pergold.research import ResearchBundle
from pergold.risk_engine import RiskEngine
from pergold.strategy import DemoParameters, Entry, Side, StrategyRegistry, SyntheticCrossover

LONG = Entry(Side.LONG, Decimal(2), Decimal("0.01"))


def test_fill_uses_next_bar_and_target_is_blocked_on_entry_bar(spot, make_bar):
    engine = RiskEngine(RiskSettings(), spot)
    bar = make_bar(0)
    engine.submit(LONG, bar)
    engine.process_bar(bar)
    assert engine.position is None

    entry_bar = make_bar(1, high="104", low="99.5")
    engine.process_bar(entry_bar)
    assert engine.position.opened_at == entry_bar.open_time
    assert not engine.trades

    both_levels = make_bar(2, high="104", low="97")
    engine.process_bar(both_levels)
    trade = engine.trades[0]
    assert trade.reason == "stop"
    assert trade.exit == Decimal("99")
    assert trade.closed_at == both_levels.close_time


def test_late_signal_skips_an_open_before_availability(spot, make_bar):
    engine = RiskEngine(RiskSettings(), spot)
    signal_bar = make_bar(0, lag=0.25)
    engine.submit(LONG, signal_bar)
    engine.process_bar(make_bar(1))
    assert engine.position is None and engine.pending is not None
    eligible = make_bar(2, low="99.5")
    engine.process_bar(eligible)
    assert engine.position.opened_at == eligible.open_time


def test_gap_stop_costs_rounding_and_short_restriction(spot, make_bar):
    settings = RiskSettings(taker_fee="0.001", spread_bps=4, slippage_bps=3, quantity_step="0.1")
    engine = RiskEngine(settings, spot)
    engine.submit(Entry(Side.SHORT, Decimal(2), Decimal("0.01")), make_bar(0))
    engine.process_bar(make_bar(1, low="99.5"))
    assert engine.position is None

    engine.submit(LONG, make_bar(1, low="99.5"))
    engine.process_bar(make_bar(2, low="99.5"))
    position = engine.position
    assert position.quantity % Decimal("0.1") == 0
    assert position.entry == Decimal("100.05")
    engine.process_bar(make_bar(3, open_="97", high="101", low="96"))
    trade = engine.trades[0]
    assert trade.reason == "stop" and trade.exit == Decimal("96.95")
    assert trade.fees == (trade.entry + trade.exit) * trade.quantity * settings.taker_fee
    assert engine.balance - settings.initial_balance == trade.net_pnl


def test_maker_target_requires_price_to_trade_through(spot, make_bar):
    settings = RiskSettings(target_liquidity="maker", maker_fee="0.0001", taker_fee="0.001")
    engine = RiskEngine(settings, spot)
    engine.submit(LONG, make_bar(0))
    engine.process_bar(make_bar(1, low="99.5"))
    engine.process_bar(make_bar(2, high="102", low="99.5"))
    assert engine.position is not None
    engine.process_bar(make_bar(3, high="102.01", low="99.5"))
    trade = engine.trades[0]
    assert trade.exit == Decimal("102")
    assert (
        trade.fees
        == (trade.entry * settings.taker_fee + trade.exit * settings.maker_fee) * trade.quantity
    )


def test_funding_and_margin_for_linear_position(make_bar):
    instrument = Instrument(market="linear", symbol="GOLDUSDT", interval="1m", price_basis="mark")
    risk = RiskSettings(leverage=2, leverage_cap=2, maintenance_margin_rate="0.1", risk_fraction=1)
    engine = RiskEngine(risk, instrument)
    first, entry_bar = make_bar(0), make_bar(1)
    engine.submit(Entry(Side.LONG, Decimal(2), Decimal("0.7")), first)
    engine.process_bar(entry_bar)
    position = engine.position
    assert position.margin <= risk.initial_balance

    funded_bar = make_bar(2, open_="100", high="105", low="35")
    settings = FundingSettings(interval_minutes=2)
    book = FundingBook(settings, instrument, [FundingEvent(funded_bar.open_time, Decimal("0.01"))])
    assert book.settlement(entry_bar) is None
    engine.apply_funding(funded_bar.open_time, *book.settlement(funded_bar))
    assert engine.total_funding == -position.quantity
    engine.process_bar(funded_bar)
    assert engine.trades[0].reason == "margin_breach"

    empty = FundingBook(settings, instrument, [])
    with pytest.raises(DataError, match="missing funding"):
        empty.settlement(funded_bar)
    last = instrument.model_copy(update={"price_basis": "last"})
    with pytest.raises(DataError, match="missing funding mark"):
        FundingBook(settings, last, list(book.events.values())).settlement(funded_bar)


class FirstClose:
    warmup_bars = 0

    def __init__(self):
        self.triggers = 0

    def reset(self):
        pass

    def on_close(self, candle, side):
        self.triggers += 1
        return LONG if self.triggers == 1 else None


def test_300x_can_breach_maintenance_before_stop_and_reconciles_costs(make_bar):
    risk = RiskSettings(
        initial_balance=1000,
        leverage=300,
        leverage_cap=500,
        maintenance_margin_rate="0.001",
        spread_bps=2,
        slippage_bps=1,
        taker_fee="0.0006",
    )
    options = RunConfig(
        instrument=Instrument(
            market="linear", symbol="GOLDUSDT", interval="1m", price_basis="mark"
        ),
        risk=risk,
        funding=FundingSettings(mode="ignore"),
        strategy_id="fixture",
        research_manifest="unused",
        min_bars=3,
    )
    candles = [make_bar(0), make_bar(1, low="99.93"), make_bar(2, low="99.70")]
    leveraged = run_backtest(candles, options, FirstClose())
    baseline = run_backtest(
        candles,
        options.model_copy(update={"risk": risk.model_copy(update={"leverage": Decimal(1)})}),
        FirstClose(),
    )
    metrics = leveraged.metrics
    assert leveraged.trades[0].reason == "margin_breach"
    assert metrics["margin_breaches"] == 1
    assert baseline.metrics["open_position"] and baseline.metrics["margin_breaches"] == 0
    assert metrics["max_entry_notional"] == baseline.metrics["max_entry_notional"]
    assert metrics["execution_cost"] > 0
    assert (
        metrics["price_movement_pnl"] - metrics["execution_cost"] - metrics["total_fees"]
        == (metrics["net_pnl"])
    )


def test_inverse_crossover_closes_short_and_opens_long_at_next_open(make_bar):
    settings = RiskSettings(taker_fee="0.0006")
    instrument = Instrument(market="linear", symbol="GOLDUSDT", interval="1m", price_basis="mark")
    options = RunConfig(
        instrument=instrument,
        risk=settings,
        funding=FundingSettings(mode="ignore"),
        strategy_id="fixture",
        research_manifest="unused",
        min_bars=6,
    )
    parameters = DemoParameters(
        fast=2, slow=4, stop_fraction="0.03", reward_multiple=2, inverse=True
    )
    sim = Simulation(options, SyntheticCrossover(parameters))
    candles = [
        make_bar(i, close=close)
        for i, close in enumerate(["100", "100", "100", "100", "100.5", "100.6", "99.5", "100"])
    ]
    for candle in candles[:5]:
        sim.step(candle)
    assert sim.risk.position is None and sim.risk.pending.intent.side is Side.SHORT
    for candle in candles[5:7]:
        sim.step(candle)
    assert sim.risk.position.side is Side.SHORT and sim.risk.pending.intent.side is Side.LONG
    sim.step(candles[7])
    trade = sim.finish().trades[0]
    assert trade.side == "short" and trade.reason == "strategy_reversal" and trade.fees > 0
    assert trade.opened_at == candles[5].open_time and trade.closed_at == candles[7].open_time
    assert sim.risk.position.side is Side.LONG and sim.risk.position.opened_at == trade.closed_at


def test_neural_crossover_scores_closed_setups_and_respects_model_cutoff(make_bar):
    steps = [make_bar(i) for i in range(17)] + [make_bar(17, close="101")]
    count = len(FEATURES)
    model = NeuralModel(
        steps[-1].open_time,
        np.zeros(count),
        np.ones(count),
        np.zeros((count, 1)),
        np.zeros(1),
        np.zeros(1),
        0.0,
        0.6,
    )
    parameters = DemoParameters(fast=2, slow=4, stop_fraction="0.015", reward_multiple=2)
    reject = NeuralCrossover(parameters, NeuralModel.from_json(model.json_data()))
    accept = NeuralCrossover(parameters, replace(model, threshold=0.4))
    premature = NeuralCrossover(
        parameters, replace(model, threshold=0.4, valid_from=steps[-1].close_time)
    )
    for strategy in (reject, accept, premature):
        assert all(strategy.on_close(bar, None) is None for bar in steps[:-1])
    assert reject.on_close(steps[-1], None) is None
    assert reject.last_score == (steps[-1].close_time, Side.SHORT, 0.5)
    assert accept.on_close(steps[-1], None).side is Side.SHORT
    assert premature.on_close(steps[-1], None) is None and premature.last_score is None


def test_incomplete_stale_and_gapped_inputs(spot, make_bar):
    options = RunConfig(
        instrument=spot,
        strategy_id="fixture",
        research_manifest="unused",
        min_bars=3,
    )
    with pytest.raises(DataError, match="insufficient history"):
        run_backtest([make_bar(0)], options, FirstClose())
    with pytest.raises(DataError, match="missing candle budget"):
        run_backtest([make_bar(0), make_bar(2), make_bar(3)], options, FirstClose())
    with pytest.raises(DataError, match="gap with an open position"):
        run_backtest(
            [make_bar(0), make_bar(1, low="99.5"), make_bar(3)],
            options.model_copy(update={"max_missing_bars": 2}),
            FirstClose(),
        )
    with pytest.raises(DataError, match="no sufficiently timely candles"):
        run_backtest([make_bar(i, lag=31) for i in range(3)], options, FirstClose())


def test_offline_fixture_and_paper_are_reproducible_without_network(root: Path, monkeypatch):
    def forbidden(*_, **__):
        pytest.fail("offline replay attempted network access")

    monkeypatch.setattr("httpx.Client", forbidden)
    config = load_config(root / "config.yaml")
    candles = read_candles(config.candles, config.instrument)
    registry = StrategyRegistry(ResearchBundle(config.research_manifest))
    first = run_backtest(candles, config, registry.build(config.strategy_id))
    paper = replay(candles, config, registry.build(config.strategy_id))
    assert first == paper
    assert first.metrics["closed_trades"] == 4
    assert first.metrics["start_balance"] == Decimal(1000)
    assert first.metrics["net_pnl"] == Decimal("10.250359364")
    assert first.metrics["total_fees"] > 0
    assert first.metrics["sharpe_annualized"] is not None
    prefix = Simulation(config, registry.build(config.strategy_id))
    for candle in candles[:25]:
        prefix.step(candle)
    assert prefix.equity == first.equity[:25]


def test_live_paper_rest_warmup_and_next_open(monkeypatch, spot, make_bar, tmp_path: Path):
    class MockREST:
        def __init__(self, _):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def latest(self, *_, **__):
            return [make_bar(0), make_bar(1)]

    async def two_bars(*_):
        for i in (2, 3):
            candle = make_bar(i, low="99.5")
            yield replace(candle, available_at=candle.close_time + timedelta(seconds=1))

    class FromThirdClose(FirstClose):
        def on_close(self, candle, side):
            self.triggers += 1
            return LONG if self.triggers == 3 else None

    monkeypatch.setattr("pergold.paper_trader.LBankREST", MockREST)
    monkeypatch.setattr("pergold.paper_trader._poll_candles", two_bars)
    config = RunConfig(
        instrument=spot, strategy_id="fixture", research_manifest="unused", min_bars=3
    )
    from pergold.logging_utils import EventLog

    result = asyncio.run(
        live_paper(
            config,
            FromThirdClose(),
            "rest",
            tmp_path,
            EventLog(),
            bars=2,
            poll_seconds=1,
            max_seconds=2,
        )
    )
    assert result.metrics["warmup_bars"] == 2
    assert result.metrics["bars"] == 4
    assert not result.metrics["open_position"]
