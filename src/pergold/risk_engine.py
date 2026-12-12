from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from .config import Instrument, RiskSettings
from .logging_utils import EventLog
from .market_data import Candle, DataError
from .strategy import Entry, Intent, Side

ZERO = Decimal(0)
BPS = Decimal(10000)


def to_step(value: Decimal, step: Decimal, upward: bool = False) -> Decimal:
    rounding = ROUND_CEILING if upward else ROUND_FLOOR
    return (value / step).to_integral_value(rounding=rounding) * step


def protective_levels(signal: Entry, entry: Decimal, step: Decimal) -> tuple[Decimal, Decimal]:
    side = signal.side
    raw_stop = signal.stop_price
    if raw_stop is None:
        assert signal.stop_fraction is not None
        raw_stop = entry * (1 - side * signal.stop_fraction)
    stop = to_step(raw_stop, step, upward=side is Side.SHORT)
    if signal.target_fraction is not None:
        raw_target = entry * (1 + side * signal.target_fraction)
    else:
        raw_target = entry + (entry - stop) * signal.reward_multiple
    target = to_step(raw_target, step, upward=side is Side.LONG)
    return stop, target


@dataclass(frozen=True)
class Pending:
    intent: Intent
    timestamp: datetime


@dataclass
class Position:
    side: Side
    quantity: Decimal
    entry: Decimal
    entry_reference: Decimal
    stop: Decimal
    target: Decimal
    margin: Decimal
    entry_fee: Decimal
    opened_at: datetime
    funding: Decimal = ZERO


@dataclass(frozen=True)
class Trade:
    side: str
    quantity: Decimal
    entry: Decimal
    exit: Decimal
    entry_reference: Decimal
    exit_reference: Decimal
    stop: Decimal
    target: Decimal
    opened_at: datetime
    closed_at: datetime
    reason: str
    gross_pnl: Decimal
    fees: Decimal
    funding: Decimal
    net_pnl: Decimal

    @property
    def price_movement_pnl(self) -> Decimal:
        direction = 1 if self.side == "long" else -1
        return direction * (self.exit_reference - self.entry_reference) * self.quantity


class RiskEngine:
    def __init__(
        self, settings: RiskSettings, instrument: Instrument, log: EventLog | None = None
    ) -> None:
        self.settings = settings
        self.instrument = instrument
        self.log = log or EventLog()
        self.balance = settings.initial_balance
        self.position: Position | None = None
        self.pending: Pending | None = None
        self.trades: list[Trade] = []
        self.total_fees = ZERO
        self.total_funding = ZERO

    @property
    def position_side(self) -> Side | None:
        return self.position.side if self.position else None

    def submit(self, intent: Intent, candle: Candle) -> None:
        if self.pending is not None:
            return
        self.pending = Pending(intent, candle.available_at)
        action = "exit"
        if isinstance(intent, Entry):
            action = "reverse" if self._reverses(intent) else "enter"
        self.log.emit(
            "signal",
            candle.close_time,
            available_at=candle.available_at.isoformat(),
            action=action,
            side=intent.side.name.lower() if isinstance(intent, Entry) else None,
        )

    def _reverses(self, entry: Entry) -> bool:
        return (
            entry.reverse_position
            and self.instrument.market == "linear"
            and self.position is not None
            and self.position.side is not entry.side
        )

    def cancel(self, timestamp: datetime, reason: str) -> None:
        if self.pending is not None:
            self.pending = None
            self.log.emit("signal_cancelled", timestamp, reason=reason)

    def equity(self, mark: Decimal) -> Decimal:
        position = self.position
        if position is None:
            return self.balance
        return self.balance + position.side * position.quantity * (mark - position.entry)

    def apply_funding(self, timestamp: datetime, rate: Decimal, mark: Decimal) -> None:
        position = self.position
        if position is None:
            return
        flow = -position.side * position.quantity * mark * rate
        position.funding += flow
        self.balance += flow
        self.total_funding += flow
        self.log.emit("funding", timestamp, rate=rate, mark=mark, cash_flow=flow)

    def process_bar(self, candle: Candle, *, settle_at_open: bool = False) -> None:
        if self.position is not None:
            self._protect(candle, at_open=True)
        if settle_at_open:
            self.cancel(candle.open_time, "paper_session_end")
            if self.position is not None:
                self._close(candle.open, candle.open_time, "paper_session_end")
            return
        self._execute_pending(candle)
        if self.position is not None and self.position.opened_at == candle.open_time:
            self._protect(candle, at_open=True)
        if self.position is not None:
            self._protect(candle, at_open=False)

    def _execute_pending(self, candle: Candle) -> None:
        pending = self.pending
        if pending is None or candle.open_time < pending.timestamp:
            return
        elapsed = candle.open_time - pending.timestamp
        if elapsed >= self.instrument.duration:
            self.cancel(candle.open_time, "signal_expired")
            return
        self.pending = None
        if isinstance(pending.intent, Entry):
            if self._reverses(pending.intent):
                self._close(candle.open, candle.open_time, "strategy_reversal")
            if self.position is None:
                self._open(pending.intent, candle)
        elif self.position is not None:
            self._close(candle.open, candle.open_time, "strategy_exit")

    def _market_fill(self, reference: Decimal, buy: bool) -> Decimal:
        settings = self.settings
        adjustment = (settings.spread_bps / 2 + settings.slippage_bps) / BPS
        adjusted = reference * (1 + adjustment if buy else 1 - adjustment)
        fill = to_step(adjusted, settings.price_step, upward=buy)
        if fill <= 0:
            raise DataError("price or tick size prevents a positive market fill")
        return fill

    def _open(self, signal: Entry, candle: Candle) -> None:
        settings = self.settings
        side = signal.side
        if self.instrument.market == "spot" and side is Side.SHORT:
            self.log.emit("entry_rejected", candle.open_time, reason="spot_short")
            return
        if self.balance <= 0:
            self.log.emit("entry_rejected", candle.open_time, reason="no_balance")
            return
        entry = self._market_fill(candle.open, buy=side is Side.LONG)
        stop, target = protective_levels(signal, entry, settings.price_step)
        distance = side * (entry - stop)
        if distance <= 0 or stop <= 0 or target <= 0:
            self.log.emit("entry_rejected", candle.open_time, reason="invalid_protective_levels")
            return
        stop_fill = self._market_fill(stop, buy=side is Side.SHORT)
        entry_fee_per_unit = entry * settings.taker_fee
        loss_per_unit = (
            side * (entry - stop_fill) + entry_fee_per_unit + stop_fill * settings.taker_fee
        )
        margin_per_unit = entry / settings.leverage
        caps = [
            self.balance * settings.risk_fraction / loss_per_unit,
            self.balance / (margin_per_unit + entry_fee_per_unit),
            self.balance * settings.max_notional_fraction * settings.leverage / entry,
        ]
        if settings.max_quantity is not None:
            caps.append(settings.max_quantity)
        if settings.max_notional is not None:
            caps.append(settings.max_notional / entry)
        quantity = to_step(min(caps), settings.quantity_step)
        if (
            quantity <= 0
            or quantity < settings.min_quantity
            or quantity * entry < settings.min_notional
        ):
            self.log.emit("entry_rejected", candle.open_time, reason="lot_or_notional_minimum")
            return
        fee = quantity * entry_fee_per_unit
        self.balance -= fee
        self.total_fees += fee
        self.position = Position(
            side=side,
            quantity=quantity,
            entry=entry,
            entry_reference=candle.open,
            stop=stop,
            target=target,
            margin=quantity * margin_per_unit,
            entry_fee=fee,
            opened_at=candle.open_time,
        )
        self.log.emit(
            "position_opened",
            candle.open_time,
            side=side.name.lower(),
            price=entry,
            reference_price=candle.open,
            quantity=quantity,
            stop=stop,
            target=target,
            fee=fee,
            margin=self.position.margin,
        )

    def _protect(self, candle: Candle, *, at_open: bool) -> None:
        position = self.position
        assert position is not None
        side = position.side
        stop, reason = position.stop, "stop"
        maintenance = self.settings.maintenance_margin_rate
        if self.settings.leverage > 1 and maintenance is not None:
            collateral = (position.margin + position.funding) / position.quantity
            margin_level = (side * position.entry - collateral) / (side - maintenance)
            if side * margin_level > side * stop:
                stop, reason = margin_level, "margin_breach"

        adverse = candle.open if at_open else (candle.low if side is Side.LONG else candle.high)
        timestamp = candle.open_time if at_open else candle.close_time
        if side * adverse <= side * stop:
            self._close(adverse if at_open else stop, timestamp, reason)
            return
        if position.opened_at == candle.open_time:
            return
        favorable = candle.open if at_open else (candle.high if side is Side.LONG else candle.low)
        maker = self.settings.target_liquidity == "maker"
        if maker:
            half_spread = self.settings.spread_bps / (2 * BPS)
            favorable *= 1 - side * half_spread
        threshold = position.target + side * self.settings.price_step if maker else position.target
        if side * favorable >= side * threshold:
            self._close(position.target, timestamp, "target", maker=maker)

    def _close(
        self, reference: Decimal, timestamp: datetime, reason: str, *, maker: bool = False
    ) -> None:
        position = self.position
        assert position is not None
        price = (
            reference if maker else self._market_fill(reference, buy=position.side is Side.SHORT)
        )
        rate = self.settings.maker_fee if maker else self.settings.taker_fee
        fee = price * position.quantity * rate
        gross = position.side * (price - position.entry) * position.quantity
        fees = position.entry_fee + fee
        trade = Trade(
            side=position.side.name.lower(),
            quantity=position.quantity,
            entry=position.entry,
            exit=price,
            entry_reference=position.entry_reference,
            exit_reference=reference,
            stop=position.stop,
            target=position.target,
            opened_at=position.opened_at,
            closed_at=timestamp,
            reason=reason,
            gross_pnl=gross,
            fees=fees,
            funding=position.funding,
            net_pnl=gross - fees + position.funding,
        )
        self.balance += gross - fee
        self.total_fees += fee
        self.trades.append(trade)
        self.position = None
        self.log.emit(
            "position_closed",
            timestamp,
            reason=reason,
            price=price,
            reference_price=reference,
            liquidity="maker" if maker else "taker",
            fee=fee,
            net_pnl=trade.net_pnl,
        )
