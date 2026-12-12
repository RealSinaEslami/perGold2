import sqlite3
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import asdict
from datetime import datetime, time, timedelta
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from threading import Lock
from typing import Annotated, Literal, get_args

from pydantic import AwareDatetime, Field

from .backtester import Simulation, SimulationResult
from .config import Instrument, RiskSettings, RunConfig, Settings
from .data_adapter import ExchangeError, LBankREST
from .funding import FundingBook, FundingEvent
from .market_data import UTC, Candle, DataError
from .neural_signal import NeuralCrossover, load_models
from .paper_accounts import PaperAccountStore
from .research import ResearchBundle
from .risk_engine import protective_levels
from .strategy import DemoParameters, Entry, StrategyRegistry

LIVE_BARS = 240
POLL_SECONDS = 5
HISTORY_HOURS = (6, 24, 72, 168)
PAPER_ACCOUNT_ID = "gold-1000"
Percent = Annotated[Decimal, Field(ge=Decimal("0.01"), lt=100, decimal_places=2)]
DashboardInterval = Literal["1m", "5m", "15m"]
SignalDirection = Literal["original", "inverse", "neural"]
INTERVALS = get_args(DashboardInterval)
DIRECTIONS = get_args(SignalDirection)
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


class WorkspaceOptions(Settings):
    stop_loss: Percent
    take_profit: Percent
    leverage: int = Field(ge=1)
    risk: Annotated[Decimal, Field(ge=Decimal("0.01"), le=100, decimal_places=2)]
    interval: DashboardInterval = "1m"
    direction: SignalDirection = "original"
    hours: int = 24
    end: AwareDatetime | None = None


class WorkspaceInputError(ValueError):
    pass


class NeuralWindowError(WorkspaceInputError):
    pass


def weekend_limit_active(at: datetime) -> bool:
    at = at.astimezone(UTC)
    day, clock = at.weekday(), at.time()
    return day == 5 or (day == 4 and clock >= time(17, 59)) or (day == 6 and clock < time(22, 31))


class TradingWorkspace:
    def __init__(
        self,
        config: RunConfig,
        exchange: LBankREST,
        account_db: Path,
        *,
        model_path: Path | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        if (
            config.instrument.symbol != "GOLDUSDT"
            or config.instrument.market != "linear"
            or config.instrument.price_basis != "mark"
            or config.instrument.interval not in INTERVALS
            or config.funding is None
            or config.funding.mode != "required"
        ):
            raise ValueError("dashboard requires the GOLDUSDT Mark profile with funding")
        self.config = config
        self.instrument = config.instrument
        self.funding = config.funding
        self.exchange = exchange
        self.account_store = PaperAccountStore(account_db)
        self.now = now
        bundle = ResearchBundle(config.research_manifest)
        self.registry = StrategyRegistry(bundle)
        self.registry.build(config.strategy_id)
        self.spec = bundle.specs[config.strategy_id]
        self.parameters = DemoParameters.model_validate(self.spec.parameters)
        self.models = load_models(model_path, self.instrument.symbol) if model_path else {}
        self.max_leverage = int(config.risk.leverage_cap)
        target = self.parameters.target_fraction or (
            self.parameters.stop_fraction * self.parameters.reward_multiple
        )
        self.defaults = WorkspaceOptions(
            stop_loss=self.parameters.stop_fraction * 100,
            take_profit=target * 100,
            leverage=min(300, self.max_leverage),
            risk=config.risk.risk_fraction * 100,
            interval=config.instrument.interval,
        )
        self._live_locks = {interval: Lock() for interval in INTERVALS}
        self._live_snapshots: dict[str, tuple[datetime, list[Candle]]] = {}
        self._history_locks = {interval: Lock() for interval in INTERVALS}
        self._history: dict[str, OrderedDict[tuple[datetime, datetime], list[Candle]]] = {
            interval: OrderedDict() for interval in INTERVALS
        }
        self._funding_cache = lru_cache(maxsize=16)(self._load_funding)

    def info(self) -> dict:
        try:
            account = self.account_store.get(PAPER_ACCOUNT_ID)
            account.check_instrument(self.instrument)
        except (DataError, sqlite3.Error):
            account = None
        return {
            "symbol": self.instrument.symbol,
            "interval": self.instrument.interval,
            "price_basis": self.instrument.price_basis,
            "initial_balance": self.config.risk.initial_balance,
            "strategy": self._strategy_info(),
            "intervals": INTERVALS,
            "directions": DIRECTIONS,
            "models": {
                interval: {"valid_from": model.valid_from.isoformat(), "threshold": model.threshold}
                for interval, model in self.models.items()
            },
            "account": (
                {"id": account.id, "balance": account.balance, "currency": account.currency}
                if account is not None
                else None
            ),
            "defaults": self.defaults.model_dump(mode="json", exclude_none=True),
            "history_hours": HISTORY_HOURS,
            "max_leverage": self.max_leverage,
            "poll_seconds": POLL_SECONDS,
        }

    def options(self, values: dict[str, str]) -> WorkspaceOptions:
        options = WorkspaceOptions.model_validate({**self.defaults.model_dump(), **values})
        if options.leverage > self.max_leverage or options.hours not in HISTORY_HOURS:
            raise WorkspaceInputError(
                "The leverage or backtest period is outside the profile limits."
            )
        return options

    def _strategy_info(self) -> dict:
        return {
            "id": self.spec.id,
            "kind": self.spec.kind,
            "fast": self.parameters.fast,
            "slow": self.parameters.slow,
        }

    def _load_funding(self, due: tuple[datetime, ...]) -> list[FundingEvent]:
        events = self.exchange.funding_history(
            self.instrument.symbol, due[0], due[-1] + timedelta(minutes=1)
        )
        missing = set(due).difference(event.timestamp for event in events)
        if missing:
            raise DataError(f"missing published funding rate at {min(missing).isoformat()}")
        return events

    def _simulate(
        self, instrument: Instrument, candles: list[Candle], options: WorkspaceOptions
    ) -> Simulation:
        risk = RiskSettings.model_validate(
            {
                **self.config.risk.model_dump(),
                "leverage": options.leverage,
                "risk_fraction": options.risk / 100,
            }
        )
        config = self.config.model_copy(
            update={
                "risk": risk,
                "instrument": instrument,
                "annual_periods": timedelta(days=365) / instrument.duration,
            }
        )
        parameters = self.parameters.model_copy(
            update={
                "stop_fraction": options.stop_loss / 100,
                "target_fraction": options.take_profit / 100,
                "inverse": options.direction == "inverse",
            }
        )
        if options.direction == "neural":
            model = self.models.get(options.interval)
            if model is None or candles[0].open_time < model.valid_from:
                raise NeuralWindowError(
                    "This window needs a trained model and candles after validation."
                )
            strategy = NeuralCrossover(parameters, model)
        else:
            strategy = self.registry.build(config.strategy_id, parameters=parameters)
        book = FundingBook(self.funding, instrument, [])
        due = tuple(candle.open_time for candle in candles if book.is_due(candle))
        if due:
            for event in self._funding_cache(due):
                book.add(event)
        simulation = Simulation(config, strategy, funding=book)
        for candle in candles:
            simulation.step(candle)
        return simulation

    @staticmethod
    def _current_position(simulation: Simulation) -> dict | None:
        position = simulation.risk.position
        if position is None:
            return None
        return {
            "side": position.side.name.lower(),
            "opened_at": position.opened_at.isoformat(),
            "entry": position.entry,
            "entry_reference": position.entry_reference,
            "stop": position.stop,
            "target": position.target,
        }

    def _suggestion(self, simulation: Simulation, candle: Candle) -> dict:
        pending = simulation.risk.pending
        suggestion = {"time": candle.close_time.isoformat(), "reference": candle.close}
        if pending is None or pending.timestamp != candle.available_at:
            return {**suggestion, "action": "hold" if simulation.risk.position else "wait"}
        if isinstance(pending.intent, Entry):
            stop, target = protective_levels(
                pending.intent, candle.close, self.config.risk.price_step
            )
            reverses = (
                pending.intent.reverse_position
                and simulation.risk.position_side is not None
                and simulation.risk.position_side is not pending.intent.side
            )
            return {
                **suggestion,
                "action": "reverse" if reverses else "enter",
                "side": pending.intent.side.name.lower(),
                "stop": stop,
                "target": target,
            }
        return {**suggestion, "action": "exit"}

    @staticmethod
    def _candles_json(candles: list[Candle], finalized_through: datetime) -> list[dict]:
        return [
            {
                "t": candle.open_time.isoformat(),
                "o": candle.open,
                "h": candle.high,
                "l": candle.low,
                "c": candle.close,
                "closed": candle.close_time <= finalized_through,
            }
            for candle in candles
        ]

    def _report(self, result: SimulationResult, options: WorkspaceOptions, source: str) -> dict:
        metrics = result.metrics
        return {
            "run": {
                "mode": "backtest" if source == "history" else "paper",
                "source": "lbank-v3-mark",
                "strategy": self.spec.id,
                "strategy_kind": self.spec.kind,
                "symbol": self.instrument.symbol,
                "interval": options.interval,
                "direction": options.direction,
                "leverage": options.leverage,
            },
            "metrics": {
                **metrics,
                "max_entry_margin": metrics["max_entry_notional"] / options.leverage,
            },
            "trades": [asdict(trade) for trade in result.trades],
            "equity": [asdict(point) for point in result.equity],
            "scenario": {},
        }

    def _recent(self, instrument: Instrument) -> tuple[datetime, list[Candle]]:
        with self._live_locks[instrument.interval]:
            clock = self.now()
            cached = self._live_snapshots.get(instrument.interval)
            if cached is not None and clock - cached[0] < timedelta(seconds=POLL_SECONDS - 1):
                return cached
            update_tail = (
                cached is not None and clock - cached[1][-1].open_time < 3 * instrument.duration
            )
            candles = self.exchange.latest(
                instrument, 5 if update_tail else LIVE_BARS + 1, now=clock, include_open=True
            )
            if not candles:
                raise DataError("the exchange returned no live candles")
            if update_tail:
                assert cached is not None
                if candles[-1].open_time < cached[1][-1].open_time:
                    raise DataError("the exchange returned an older live candle window")
                head = [row for row in cached[1] if row.open_time < candles[0].open_time]
                candles = (head + candles)[-(LIVE_BARS + 1) :]
            self._live_snapshots[instrument.interval] = clock, candles
            return clock, candles

    def live(self, options: WorkspaceOptions) -> dict:
        instrument = self.instrument.model_copy(update={"interval": options.interval})
        clock, candles = self._recent(instrument)
        closed = [candle for candle in candles if candle.close_time <= clock][-LIVE_BARS:]
        entry_limit = (
            min(self.max_leverage, 100) if weekend_limit_active(clock) else self.max_leverage
        )
        payload = {
            "as_of": clock.isoformat(),
            "candles": self._candles_json(candles, clock),
            "settings": options.model_dump(mode="json", exclude={"end", "hours"}),
            "strategy": self._strategy_info(),
            "market_leverage_limit": entry_limit,
        }
        if not closed or clock - closed[-1].close_time >= instrument.duration + timedelta(
            seconds=30
        ):
            return {**payload, "issue": "stale"}
        try:
            simulation = self._simulate(instrument, closed, options)
            position = self._current_position(simulation)
            suggestion = self._suggestion(simulation, closed[-1])
            report = self._report(simulation.finish(), options, "live")
        except (DataError, ExchangeError):
            return {**payload, "issue": "incomplete"}
        scoring = None
        if isinstance(simulation.strategy, NeuralCrossover) and simulation.strategy.last_score:
            at, side, score = simulation.strategy.last_score
            scoring = {
                "time": at.isoformat(),
                "side": side.name.lower(),
                "value": score,
                "threshold": simulation.strategy.model.threshold,
            }
        return {
            **payload,
            "position": position,
            "suggestion": suggestion,
            "model_score": scoring,
            "report": report,
            "window": {
                "start": closed[0].open_time.isoformat(),
                "end": closed[-1].close_time.isoformat(),
            },
        }

    def _historical_candles(
        self, instrument: Instrument, start: datetime, end: datetime
    ) -> list[Candle]:
        with self._history_locks[instrument.interval]:
            cache = self._history[instrument.interval]
            key = start, end
            if key not in cache:
                rows = self.exchange.history(instrument, start, end, now=end)
                if (
                    len(rows) != (end - start) // instrument.duration
                    or rows[0].open_time != start
                    or rows[-1].close_time != end
                ):
                    raise DataError("LBank returned an incomplete historical candle window")
                cache[key] = rows
                if len(cache) > len(HISTORY_HOURS):
                    cache.popitem(last=False)
            cache.move_to_end(key)
            return cache[key]

    def backtest(self, options: WorkspaceOptions) -> dict:
        latest_end = (self.now() - timedelta(seconds=2)).replace(second=0, microsecond=0)
        cutoff = options.end.astimezone(UTC) if options.end else latest_end
        if (
            cutoff > latest_end
            or cutoff < latest_end - timedelta(days=90)
            or cutoff.second
            or cutoff.microsecond
        ):
            raise WorkspaceInputError("Backtest end must be a recent, fully closed minute.")
        instrument = self.instrument.model_copy(update={"interval": options.interval})
        end = cutoff - (cutoff - EPOCH) % instrument.duration
        start = end - timedelta(hours=options.hours)
        candles = self._historical_candles(instrument, start, end)
        simulation = self._simulate(instrument, candles, options)
        position = self._current_position(simulation)
        result = simulation.finish()
        comparison = {options.direction: result.metrics}
        model = self.models.get(options.interval)
        for direction in DIRECTIONS:
            if direction in comparison or (
                direction == "neural" and (model is None or start < model.valid_from)
            ):
                continue
            candidate = options.model_copy(update={"direction": direction})
            comparison[direction] = self._simulate(instrument, candles, candidate).finish().metrics
        return {
            "report": self._report(result, options, "history"),
            "comparison": comparison,
            "model_valid_from": model.valid_from.isoformat() if model else None,
            "position": position,
            "candles": self._candles_json(candles, end),
            "strategy": self._strategy_info(),
            "settings": options.model_dump(mode="json", exclude={"end"}),
            "cutoff": cutoff.isoformat(),
            "window": {"start": start.isoformat(), "end": end.isoformat()},
        }
