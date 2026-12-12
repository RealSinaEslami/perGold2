from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

PublicMarket = Literal["spot", "linear"]
Market = Literal["spot", "linear", "reference"]
PriceBasis = Literal["last", "mark", "index", "reference"]
Interval = Literal["1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d", "1w"]
Positive = Annotated[Decimal, Field(gt=0)]
NonNegative = Annotated[Decimal, Field(ge=0)]
Fraction = Annotated[Decimal, Field(ge=0, lt=1)]


def interval_duration(interval: Interval) -> timedelta:
    unit_seconds = {"m": 60, "h": 3600, "d": 86400, "w": 604800}
    return timedelta(seconds=int(interval[:-1]) * unit_seconds[interval[-1]])


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Instrument(Settings):
    market: Market
    symbol: str = Field(pattern=r"^[A-Za-z0-9._/-]{1,48}$")
    interval: Interval
    price_basis: PriceBasis = "last"

    @model_validator(mode="after")
    def check_basis(self) -> "Instrument":
        allowed = {
            "spot": {"last"},
            "linear": {"last", "mark", "index"},
            "reference": {"reference"},
        }
        if self.price_basis not in allowed[self.market]:
            raise ValueError(f"{self.price_basis} is incompatible with {self.market}")
        return self

    @property
    def duration(self) -> timedelta:
        return interval_duration(self.interval)


class RiskSettings(Settings):
    initial_balance: Positive = Decimal("1000")
    risk_fraction: Annotated[Decimal, Field(gt=0, le=1)] = Decimal("0.01")
    max_notional_fraction: Annotated[Decimal, Field(gt=0, le=1)] = Decimal("1")
    price_step: Positive = Decimal("0.01")
    quantity_step: Positive = Decimal("0.001")
    min_quantity: NonNegative = Decimal("0")
    max_quantity: Positive | None = None
    min_notional: NonNegative = Decimal("0")
    max_notional: Positive | None = None
    maker_fee: Fraction = Decimal("0")
    taker_fee: Fraction = Decimal("0")
    spread_bps: Annotated[Decimal, Field(ge=0, lt=10000)] = Decimal("0")
    slippage_bps: Annotated[Decimal, Field(ge=0, lt=5000)] = Decimal("0")
    target_liquidity: Literal["maker", "taker"] = "taker"
    leverage: Positive = Decimal("1")
    leverage_cap: Positive = Decimal("1")
    maintenance_margin_rate: Fraction | None = None

    @model_validator(mode="after")
    def check_limits(self) -> "RiskSettings":
        if not Decimal(1) <= self.leverage <= self.leverage_cap:
            raise ValueError("leverage must be between 1 and leverage_cap")
        if self.leverage > 1 and (
            self.maintenance_margin_rate is None
            or not 0 < self.maintenance_margin_rate < 1 / self.leverage
        ):
            raise ValueError("leveraged simulation requires a compatible maintenance margin rate")
        if self.max_quantity is not None and self.max_quantity < self.min_quantity:
            raise ValueError("max_quantity is below min_quantity")
        if self.max_notional is not None and self.max_notional < self.min_notional:
            raise ValueError("max_notional is below min_notional")
        return self


class FundingSettings(Settings):
    mode: Literal["required", "ignore"] = "required"
    file: Path | None = None
    interval_minutes: int | None = Field(default=None, gt=0)
    utc_offset_minutes: int = Field(default=0, ge=0)
    allow_open_proxy: bool = False

    @model_validator(mode="after")
    def check_schedule(self) -> "FundingSettings":
        if self.mode == "required" and self.interval_minutes is None:
            raise ValueError("funding.interval_minutes is required for funding simulation")
        if self.interval_minutes is not None and self.utc_offset_minutes >= self.interval_minutes:
            raise ValueError("funding UTC offset must be below its interval")
        return self


class RunConfig(Settings):
    instrument: Instrument
    strategy_id: str = Field(min_length=1)
    research_manifest: Path
    candles: Path | None = None
    output_dir: Path = Path("runs")
    min_bars: int = Field(default=20, ge=2)
    max_missing_bars: int = Field(default=0, ge=0)
    max_candle_delay_seconds: float = Field(default=30.0, ge=0, allow_inf_nan=False)
    annual_periods: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    risk: RiskSettings = Field(default_factory=RiskSettings)
    funding: FundingSettings | None = None

    @model_validator(mode="after")
    def check_market(self) -> "RunConfig":
        if self.instrument.market == "linear":
            if self.funding is None:
                raise ValueError("linear instruments require an explicit funding configuration")
            return self
        if self.risk.leverage != 1 or self.funding is not None:
            raise ValueError("leverage and funding are only supported on linear instruments")
        return self


def load_config(path: Path) -> RunConfig:
    config = RunConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf-8-sig")))
    relative_paths = {
        field: path.parent / getattr(config, field)
        for field in ("research_manifest", "candles", "output_dir")
        if getattr(config, field) is not None
    }
    if config.funding is not None and config.funding.file is not None:
        relative_paths["funding"] = config.funding.model_copy(
            update={"file": path.parent / config.funding.file}
        )
    return config.model_copy(update=relative_paths)
