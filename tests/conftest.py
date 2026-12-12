from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from pergold.config import Instrument
from pergold.market_data import Candle

ROOT = Path(__file__).resolve().parents[1]
START = datetime(2026, 1, 1, tzinfo=timezone.utc)


@pytest.fixture
def root() -> Path:
    return ROOT


@pytest.fixture
def spot() -> Instrument:
    return Instrument(market="spot", symbol="xaut_usdt", interval="1m")


@pytest.fixture
def make_bar():
    def create(
        index: int,
        open_: str = "100",
        high: str = "101",
        low: str = "99",
        close: str = "100",
        lag: float = 0,
    ) -> Candle:
        start = START + timedelta(minutes=index)
        end = start + timedelta(minutes=1)
        return Candle(
            start, end, end + timedelta(seconds=lag), *map(Decimal, (open_, high, low, close, "1"))
        )

    return create
