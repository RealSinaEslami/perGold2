from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

from .backtester import SimulationResult, run_backtest
from .config import RiskSettings, RunConfig
from .logging_utils import sha256_file, write_json
from .market_data import Candle, DataError, read_candles
from .neural_signal import (
    FEATURES,
    MODEL_VERSION,
    NeuralCrossover,
    NeuralModel,
    SetupFeatures,
    sigmoid,
)
from .research import ResearchBundle
from .strategy import DemoParameters, Side, StrategyRegistry
from .workspace import INTERVALS

HOLDOUT = timedelta(days=7)
TRAIN_LENGTH = timedelta(days=14)
HIDDEN_WIDTH = 12


def trade_examples(
    candles: list[Candle], baseline: SimulationResult
) -> tuple[np.ndarray, np.ndarray]:
    trades = {trade.opened_at: trade for trade in baseline.trades}
    features = SetupFeatures()
    vectors, labels = [], []
    for candle in candles:
        features.add(candle)
        trade = trades.get(candle.close_time)
        if trade is None:
            continue
        vector = features.vector(Side[trade.side.upper()])
        if vector is not None:
            vectors.append(vector)
            labels.append(trade.net_pnl > 0)
    return np.asarray(vectors, dtype=float), np.asarray(labels, dtype=float)


def fit_neural_model(rows: np.ndarray, labels: np.ndarray, valid_from: datetime) -> NeuralModel:
    if len(labels) < 40 or not 0 < labels.sum() < len(labels):
        raise DataError(
            "Neural training requires at least 40 settled examples with wins and losses"
        )
    center = rows.mean(axis=0)
    scale = rows.std(axis=0)
    scale[scale < 1e-6] = 1
    x = np.clip((rows - center) / scale, -5, 5)
    rng = np.random.default_rng(42)
    hidden = rng.normal(0, 0.23, (len(FEATURES), HIDDEN_WIDTH))
    hidden_bias = np.zeros(HIDDEN_WIDTH)
    output = rng.normal(0, 0.16, HIDDEN_WIDTH)
    output_bias = 0.0
    positive_weight = min(20.0, float((len(labels) - labels.sum()) / labels.sum()))
    weights = np.where(labels == 1, positive_weight, 1.0)
    weights /= weights.sum()
    for _ in range(220):
        layer = np.tanh(x @ hidden + hidden_bias)
        logit_gradient = (sigmoid(layer @ output + output_bias) - labels) * weights
        hidden_gradient = (logit_gradient[:, None] * output) * (1 - layer**2)
        hidden -= 0.075 * (x.T @ hidden_gradient + 0.003 * hidden)
        hidden_bias -= 0.075 * hidden_gradient.sum(axis=0)
        output -= 0.075 * (layer.T @ logit_gradient + 0.003 * output)
        output_bias -= 0.075 * float(logit_gradient.sum())
    return NeuralModel(valid_from, center, scale, hidden, hidden_bias, output, output_bias, 0.5)


def train_signal_models(config: RunConfig, data: Path, destination: Path) -> dict:
    if config.funding is None or config.funding.mode != "required":
        raise DataError("Training requires the GOLDUSDT profile and recorded funding rates")
    if (destination / "model.json").exists() or (destination / "report.json").exists():
        raise ValueError("Training outputs already exist. Choose another --output directory.")
    risk = RiskSettings.model_validate(
        {**config.risk.model_dump(), "leverage": min(300, config.risk.leverage_cap)}
    )
    funding_path = data / "funding.csv"
    funding = config.funding.model_copy(update={"file": funding_path})
    registry = StrategyRegistry(ResearchBundle(config.research_manifest))
    registry.build(config.strategy_id)
    params = DemoParameters.model_validate(registry.research.specs[config.strategy_id].parameters)
    original = params.model_copy(
        update={"target_fraction": params.stop_fraction * params.reward_multiple}
    )
    inverse = original.model_copy(update={"inverse": True})
    models, results = {}, {}
    for interval in INTERVALS:
        instrument = config.instrument.model_copy(update={"interval": interval})
        simulation_config = config.model_copy(
            update={
                "instrument": instrument,
                "risk": risk,
                "funding": funding,
                "annual_periods": timedelta(days=365) / instrument.duration,
            }
        )
        csv_path = data / f"{interval}.csv"
        candles = read_candles(csv_path, instrument)
        if len(candles) < (TRAIN_LENGTH + 2 * HOLDOUT) // instrument.duration:
            raise DataError(f"{interval}: need 28 days of closed candles")
        end = candles[-1].close_time
        test_start = end - HOLDOUT
        validation_start = test_start - HOLDOUT
        train_start = validation_start - TRAIN_LENGTH
        train = [row for row in candles if train_start <= row.open_time < validation_start]
        validation = [row for row in candles if validation_start <= row.open_time < test_start]
        test = [row for row in candles if test_start <= row.open_time < end]
        for rows, length in ((train, TRAIN_LENGTH), (validation, HOLDOUT), (test, HOLDOUT)):
            if len(rows) != length // instrument.duration:
                raise DataError(f"{interval}: incomplete training, validation or test window")

        training_inverse = run_backtest(
            train, simulation_config, registry.build(config.strategy_id, parameters=inverse)
        )
        train_rows, labels = trade_examples(train, training_inverse)
        model = fit_neural_model(train_rows, labels, validation_start)
        validation_inverse = run_backtest(
            validation, simulation_config, registry.build(config.strategy_id, parameters=inverse)
        )
        validation_rows, _ = trade_examples(validation, validation_inverse)
        if not len(validation_rows):
            raise DataError(f"{interval}: no validation trade examples")
        thresholds = [
            0.0,
            *np.quantile(model.scores(validation_rows), [0.5, 0.65, 0.8, 0.9, 0.95]).tolist(),
        ]
        minimum = min(
            validation_inverse.metrics["closed_trades"], max(5, len(validation_rows) // 15)
        )
        checked = []
        for threshold in thresholds:
            candidate = replace(model, threshold=threshold)
            result = run_backtest(
                validation, simulation_config, NeuralCrossover(inverse, candidate)
            )
            checked.append((candidate, result.metrics))
        chosen, validation_metrics = max(
            checked,
            key=lambda item: (item[1]["closed_trades"] >= minimum, item[1]["net_pnl"]),
        )
        published = replace(chosen, valid_from=test_start)

        # All weights and the entry threshold are fixed before the holdout runs.
        holdout = {}
        for direction, strategy in (
            ("original", registry.build(config.strategy_id, parameters=original)),
            ("inverse", registry.build(config.strategy_id, parameters=inverse)),
            ("neural", NeuralCrossover(inverse, published)),
        ):
            holdout[direction] = run_backtest(test, simulation_config, strategy).metrics
        models[interval] = published.json_data()
        results[interval] = {
            "train": {
                "start": train_start,
                "end": validation_start,
                "candles": len(train),
                "labelled_trades": len(labels),
                "winning_labels": int(labels.sum()),
            },
            "validation": {
                "start": validation_start,
                "end": test_start,
                "threshold": published.threshold,
                "metrics": validation_metrics,
                "tested_thresholds": [
                    {"threshold": item.threshold, "metrics": metrics} for item, metrics in checked
                ],
            },
            "holdout": {"start": test_start, "end": end, "metrics": holdout},
            "data_sha256": sha256_file(csv_path),
        }

    report = {
        "symbol": config.instrument.symbol,
        "network_layers": [len(FEATURES), HIDDEN_WIDTH, 1],
        "label": "profitable settled inverse crossover trade after simulated costs and funding",
        "risk": risk.model_dump(mode="json"),
        "stop_loss_percent": original.stop_fraction * 100,
        "take_profit_percent": original.target_fraction * 100,
        "funding_sha256": sha256_file(funding_path),
        "intervals": results,
    }
    destination.mkdir(parents=True, exist_ok=True)
    write_json(destination / "report.json", report)
    write_json(
        destination / "model.json",
        {
            "version": MODEL_VERSION,
            "symbol": config.instrument.symbol,
            "features": FEATURES,
            "models": models,
        },
    )
    return report
