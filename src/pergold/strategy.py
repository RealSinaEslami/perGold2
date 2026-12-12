from collections import deque
from dataclasses import dataclass
from decimal import Decimal
from enum import IntEnum
from typing import Protocol

from pydantic import Field, model_validator

from .config import Positive, Settings
from .market_data import Candle
from .research import ResearchBundle


class Side(IntEnum):
    LONG = 1
    SHORT = -1


@dataclass(frozen=True)
class Entry:
    side: Side
    reward_multiple: Decimal
    stop_fraction: Decimal | None = None
    stop_price: Decimal | None = None
    target_fraction: Decimal | None = None
    reverse_position: bool = False

    def __post_init__(self) -> None:
        if (self.stop_fraction is None) == (self.stop_price is None):
            raise ValueError("entry needs exactly one stop specification")
        if not self.reward_multiple.is_finite() or self.reward_multiple <= 0:
            raise ValueError("reward_multiple must be positive and finite")
        if self.stop_fraction is not None and (
            not self.stop_fraction.is_finite() or not 0 < self.stop_fraction < 1
        ):
            raise ValueError("stop_fraction must be between zero and one")
        if self.stop_price is not None and (
            not self.stop_price.is_finite() or self.stop_price <= 0
        ):
            raise ValueError("stop_price must be positive and finite")
        if self.target_fraction is not None and (
            not self.target_fraction.is_finite() or not 0 < self.target_fraction < 1
        ):
            raise ValueError("target_fraction must be between zero and one")


@dataclass(frozen=True)
class Exit:
    """Request a market exit at the next eligible bar."""


Intent = Entry | Exit


class Strategy(Protocol):
    warmup_bars: int

    def on_close(self, candle: Candle, position_side: Side | None) -> Intent | None: ...

    def reset(self) -> None: ...


class DemoParameters(Settings):
    fast: int = Field(ge=1)
    slow: int = Field(ge=2)
    stop_fraction: Decimal = Field(gt=0, lt=1)
    reward_multiple: Positive
    target_fraction: Decimal | None = Field(default=None, gt=0, lt=1)
    inverse: bool = False

    @model_validator(mode="after")
    def check_windows(self) -> "DemoParameters":
        if self.fast >= self.slow:
            raise ValueError("fast SMA must be shorter than slow SMA")
        return self


class SyntheticCrossover:
    """SMA crossover for checking the simulator with synthetic data."""

    def __init__(self, parameters: DemoParameters) -> None:
        self.parameters = parameters
        self.warmup_bars = parameters.slow + 1
        self.closes: deque[Decimal] = deque(maxlen=parameters.slow)
        self.previous: Decimal | None = None

    def reset(self) -> None:
        self.closes.clear()
        self.previous = None

    def on_close(self, candle: Candle, position_side: Side | None) -> Intent | None:
        self.closes.append(candle.close)
        if len(self.closes) < self.parameters.slow:
            return None
        fast, slow = self.parameters.fast, self.parameters.slow
        current = sum(list(self.closes)[-fast:]) / fast - sum(self.closes) / slow
        previous, self.previous = self.previous, current
        if previous is None:
            return None
        rising = previous <= 0 < current
        falling = previous >= 0 > current
        if self.parameters.inverse:
            if rising and position_side is not Side.SHORT:
                return self._entry(Side.SHORT)
            if falling and position_side is not Side.LONG:
                return self._entry(Side.LONG)
        elif rising and position_side is None:
            return self._entry(Side.LONG)
        elif falling and position_side is Side.LONG:
            return Exit()
        return None

    def _entry(self, side: Side) -> Entry:
        return Entry(
            side,
            self.parameters.reward_multiple,
            self.parameters.stop_fraction,
            target_fraction=self.parameters.target_fraction,
            reverse_position=self.parameters.inverse,
        )


class InactiveStrategy(ValueError):
    """An incomplete strategy was requested."""


class StrategyRegistry:
    def __init__(self, research: ResearchBundle) -> None:
        self.research = research

    def build(self, strategy_id: str, *, parameters: DemoParameters | None = None) -> Strategy:
        spec = self.research.specs.get(strategy_id)
        if spec is None:
            raise ValueError(f"unknown strategy: {strategy_id}")
        if spec.status == "inactive":
            raise InactiveStrategy(f"{spec.name}: {spec.reason_fa}")
        if spec.id == "synthetic_crossover" and spec.kind == "synthetic/test-only":
            return SyntheticCrossover(parameters or DemoParameters.model_validate(spec.parameters))
        raise InactiveStrategy(f"{spec.name}: no reviewed implementation is registered")
