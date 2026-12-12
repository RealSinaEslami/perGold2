import math
import statistics
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from .config import RunConfig
from .funding import FundingBook, read_funding
from .logging_utils import EventLog
from .market_data import Candle, DataError, gap_between, normalize_candles
from .risk_engine import RiskEngine, Trade
from .strategy import Strategy


@dataclass(frozen=True)
class EquityPoint:
    timestamp: datetime
    balance: Decimal
    equity: Decimal


@dataclass(frozen=True)
class SimulationResult:
    trades: list[Trade]
    equity: list[EquityPoint]
    metrics: dict[str, Any]


class Simulation:
    """Consume only finalized candles, in event and availability order."""

    def __init__(
        self,
        config: RunConfig,
        strategy: Strategy,
        log: EventLog | None = None,
        funding: FundingBook | None = None,
    ) -> None:
        self.config = config
        self.log = log or EventLog()
        self.strategy = strategy
        self.risk = RiskEngine(config.risk, config.instrument, self.log)
        self.funding = funding
        if config.funding is not None and self.funding is None:
            if config.funding.mode == "required" and config.funding.file is None:
                raise DataError("funding.file is required for offline linear simulation")
            events = (
                read_funding(config.funding.file, config.instrument.symbol)
                if config.funding.mode == "required" and config.funding.file
                else []
            )
            self.funding = FundingBook(config.funding, config.instrument, events)
        self.previous: Candle | None = None
        self.equity: list[EquityPoint] = []
        self.missing_bars = 0
        self.stale_bars = 0
        self.warmup_bars = 0

    def step(self, candle: Candle, *, warmup: bool = False, settle_at_open: bool = False) -> None:
        duration = self.config.instrument.duration
        if candle.close_time - candle.open_time != duration:
            raise DataError(f"unexpected candle interval at {candle.open_time.isoformat()}")
        if self.previous is not None:
            if candle.available_at < self.previous.available_at:
                raise DataError("candles arrived out of availability order")
            gap = gap_between(self.previous, candle, duration)
            if gap is not None:
                self.missing_bars += gap.missing
                self.log.emit("candle_gap", gap.start, end=gap.end.isoformat(), missing=gap.missing)
                if self.risk.position is not None:
                    raise DataError(f"gap with an open position at {gap.start.isoformat()}")
                if self.missing_bars > self.config.max_missing_bars:
                    raise DataError(f"missing candle budget exceeded at {gap.start.isoformat()}")
                self.risk.cancel(gap.start, "candle_gap")
                self.strategy.reset()

        if warmup:
            self.warmup_bars += 1
        else:
            self._process(candle, settle_at_open=settle_at_open)
        delayed = candle.available_at - candle.close_time
        stale = delayed > timedelta(seconds=self.config.max_candle_delay_seconds)
        if stale and not warmup:
            self.stale_bars += 1
            self.log.emit("stale_candle", candle.close_time, delay_seconds=delayed.total_seconds())
        if not settle_at_open:
            intent = self.strategy.on_close(candle, self.risk.position_side)
            if intent is not None and not (warmup or stale):
                self.risk.submit(intent, candle)

        self.previous = candle
        self.equity.append(
            EquityPoint(candle.close_time, self.risk.balance, self.risk.equity(candle.close))
        )

    def _process(self, candle: Candle, *, settle_at_open: bool) -> None:
        if self.funding is not None:
            settlement = self.funding.settlement(candle)
            if settlement is not None:
                self.risk.apply_funding(candle.open_time, *settlement)
        self.risk.process_bar(candle, settle_at_open=settle_at_open)

    def finish(self) -> SimulationResult:
        minimum = max(self.config.min_bars, self.strategy.warmup_bars + 1)
        if len(self.equity) < minimum:
            raise DataError(
                f"insufficient history: got {len(self.equity)} closed candles, need {minimum}"
            )
        if len(self.equity) == self.warmup_bars + self.stale_bars:
            raise DataError("no sufficiently timely candles after warmup")
        self.risk.cancel(self.equity[-1].timestamp, "end_of_data")
        metrics = self._metrics()
        self.log.emit("metrics", self.equity[-1].timestamp, **metrics)
        return SimulationResult(self.risk.trades, self.equity, metrics)

    def _metrics(self) -> dict[str, Any]:
        initial = self.config.risk.initial_balance
        previous, peak = initial, initial
        max_drawdown = Decimal(0)
        returns = []
        for point in self.equity[self.warmup_bars :]:
            peak = max(peak, point.equity)
            max_drawdown = max(max_drawdown, (peak - point.equity) / peak)
            if previous > 0:
                returns.append(float(point.equity / previous - 1))
            previous = point.equity
        trades = self.risk.trades
        profits = sum((trade.net_pnl for trade in trades if trade.net_pnl > 0), Decimal(0))
        losses = -sum((trade.net_pnl for trade in trades if trade.net_pnl < 0), Decimal(0))
        price_movement_pnl = sum((trade.price_movement_pnl for trade in trades), Decimal(0))
        execution_cost = sum(
            (trade.price_movement_pnl - trade.gross_pnl for trade in trades), Decimal(0)
        )
        max_entry_notional = max(
            (trade.entry * trade.quantity for trade in trades), default=Decimal(0)
        )
        position = self.risk.position
        if position is not None:
            assert self.previous is not None
            price_movement_pnl += (
                position.side * position.quantity * (self.previous.close - position.entry_reference)
            )
            execution_cost += (
                position.side * position.quantity * (position.entry - position.entry_reference)
            )
            max_entry_notional = max(max_entry_notional, position.entry * position.quantity)
        periods = self.config.annual_periods
        deviation = statistics.stdev(returns) if len(returns) >= 2 else 0
        contiguous = len(returns) == len(self.equity) - self.warmup_bars and not self.missing_bars
        sharpe = (
            statistics.mean(returns) / deviation * math.sqrt(periods)
            if periods is not None and contiguous and deviation > 0
            else None
        )
        return {
            "bars": len(self.equity),
            "warmup_bars": self.warmup_bars,
            "missing_bars": self.missing_bars,
            "stale_bars": self.stale_bars,
            "start_balance": initial,
            "ending_balance": self.risk.balance,
            "ending_equity": self.equity[-1].equity,
            "net_pnl": self.equity[-1].equity - initial,
            "max_drawdown": max_drawdown,
            "profit_factor": profits / losses if losses else None,
            "expectancy": (profits - losses) / len(trades) if trades else None,
            "sharpe_annualized": sharpe,
            "annual_periods": periods,
            "closed_trades": len(trades),
            "wins": sum(t.net_pnl > 0 for t in trades),
            "losses": sum(t.net_pnl < 0 for t in trades),
            "total_fees": self.risk.total_fees,
            "net_funding": self.risk.total_funding,
            "price_movement_pnl": price_movement_pnl,
            "execution_cost": execution_cost,
            "max_entry_notional": max_entry_notional,
            "margin_breaches": sum(trade.reason == "margin_breach" for trade in trades),
            "open_position": self.risk.position is not None,
        }


def run_backtest(
    candles: Iterable[Candle], config: RunConfig, strategy: Strategy, log: EventLog | None = None
) -> SimulationResult:
    simulation = Simulation(config, strategy, log)
    ordered = normalize_candles(candles, config.instrument.duration)
    for candle in ordered:
        simulation.step(candle)
    return simulation.finish()
