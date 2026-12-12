import json
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import numpy as np

from .market_data import Candle, parse_time
from .strategy import DemoParameters, Entry, Exit, Intent, Side, SyntheticCrossover

FEATURES = (
    "side",
    "return_1",
    "return_3",
    "return_8",
    "return_16",
    "range_4",
    "range_16",
    "body",
    "close_location",
    "moving_average_gap",
)
LOOKBACK = 17
MODEL_VERSION = 1
DEFAULT_SIGNAL_MODEL = Path("runs/neural-signal/model.json")


class SetupFeatures:
    def __init__(self) -> None:
        self.bars: deque[Candle] = deque(maxlen=LOOKBACK)

    def add(self, candle: Candle) -> None:
        self.bars.append(candle)

    def vector(self, side: Side) -> tuple[float, ...] | None:
        if len(self.bars) < LOOKBACK:
            return None
        bars = list(self.bars)
        closes = [float(bar.close) for bar in bars]
        last = bars[-1]
        price = closes[-1]
        low, high, opened = float(last.low), float(last.high), float(last.open)
        ranges = [float(bar.high - bar.low) / price * 10_000 for bar in bars[-16:]]
        location = (2 * price - high - low) / (high - low) if high > low else 0.0
        sma_gap = (sum(closes[-2:]) / 2 - sum(closes[-4:]) / 4) / price * 10_000
        return (
            float(side),
            *(side * (price / closes[-1 - lag] - 1) * 10_000 for lag in (1, 3, 8, 16)),
            sum(ranges[-4:]) / 4,
            sum(ranges) / 16,
            side * (price / opened - 1) * 10_000,
            side * location,
            side * sma_gap,
        )


def sigmoid(values):
    return 1 / (1 + np.exp(-np.clip(values, -35, 35)))


@dataclass(frozen=True)
class NeuralModel:
    valid_from: datetime
    center: np.ndarray
    scale: np.ndarray
    hidden: np.ndarray
    hidden_bias: np.ndarray
    output: np.ndarray
    output_bias: float
    threshold: float

    def scores(self, features: np.ndarray) -> np.ndarray:
        standardized = np.clip((features - self.center) / self.scale, -5, 5)
        hidden = np.tanh(standardized @ self.hidden + self.hidden_bias)
        return sigmoid(hidden @ self.output + self.output_bias)

    def json_data(self) -> dict:
        return {
            "valid_from": self.valid_from.isoformat(),
            "center": self.center.tolist(),
            "scale": self.scale.tolist(),
            "hidden": self.hidden.tolist(),
            "hidden_bias": self.hidden_bias.tolist(),
            "output": self.output.tolist(),
            "output_bias": self.output_bias,
            "threshold": self.threshold,
        }

    @classmethod
    def from_json(cls, data: dict) -> "NeuralModel":
        arrays = {
            name: np.asarray(data[name], dtype=float)
            for name in ("center", "scale", "hidden", "hidden_bias", "output")
        }
        count = len(FEATURES)
        width = arrays["output"].size
        shapes = {
            "center": (count,),
            "scale": (count,),
            "hidden": (count, width),
            "hidden_bias": (width,),
            "output": (width,),
        }
        bias, threshold = float(data["output_bias"]), float(data["threshold"])
        if (
            not width
            or any(
                array.shape != shapes[name] or not np.isfinite(array).all()
                for name, array in arrays.items()
            )
            or not (arrays["scale"] > 0).all()
            or not np.isfinite(bias)
            or not 0 <= threshold <= 1
        ):
            raise ValueError("Invalid neural model weights or threshold")
        return cls(parse_time(data["valid_from"]), **arrays, output_bias=bias, threshold=threshold)


def load_models(path: Path, symbol: str) -> dict[str, NeuralModel]:
    if not path.is_file():
        return {}
    data = json.loads(path.read_bytes())
    if (
        data.get("version") != MODEL_VERSION
        or data.get("symbol") != symbol
        or tuple(data.get("features", ())) != FEATURES
    ):
        raise ValueError("Neural model format, input features or symbol do not match")
    return {interval: NeuralModel.from_json(model) for interval, model in data["models"].items()}


class NeuralCrossover:
    """Score inverse crossover entries and close at the next opposite crossover."""

    warmup_bars = LOOKBACK

    def __init__(self, parameters: DemoParameters, model: NeuralModel) -> None:
        self.crossovers = SyntheticCrossover(parameters.model_copy(update={"inverse": True}))
        self.model = model
        self.features = SetupFeatures()
        self.last_score: tuple[datetime, Side, float] | None = None

    def reset(self) -> None:
        self.features.bars.clear()
        self.crossovers.reset()
        self.last_score = None

    def on_close(self, candle: Candle, position_side: Side | None) -> Intent | None:
        self.features.add(candle)
        candidate = self.crossovers.on_close(candle, None)
        if not isinstance(candidate, Entry) or candidate.side is position_side:
            return None
        vector = self.features.vector(candidate.side)
        if vector is None or candle.open_time < self.model.valid_from:
            return None
        score = float(self.model.scores(np.asarray(vector)))
        self.last_score = candle.close_time, candidate.side, score
        if score >= self.model.threshold:
            return candidate
        return Exit() if position_side is not None else None
