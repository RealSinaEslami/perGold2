import json
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import yaml

from pergold.cli import main
from pergold.market_data import DataError


def test_cli_backtest_exports_metrics_trades_and_evidence_log(root: Path, tmp_path: Path):
    values = yaml.safe_load((root / "config.yaml").read_text(encoding="utf-8"))
    for key in ("research_manifest", "candles"):
        values[key] = str(root / values[key])
    values["output_dir"] = str(tmp_path / "runs")
    config = tmp_path / "config.yaml"
    config.write_text(yaml.safe_dump(values), encoding="utf-8")
    call = [sys.executable, "-m", "pergold", "backtest", "--config", str(config)]
    result = subprocess.run(call, cwd=root, capture_output=True, encoding="utf-8")
    assert result.returncode == 0, result.stderr
    summary = json.loads(result.stdout)
    output = Path(summary["output"])
    assert summary["kind"] == "synthetic/test-only"
    assert (
        summary["closed_trades"]
        == json.loads((output / "metrics.json").read_bytes())["closed_trades"]
        == 4
    )
    for file in ("run.json", "equity.csv", "trades.csv"):
        assert (output / file).is_file()
    events = [
        json.loads(line)
        for line in (output / "events.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert any(
        event["event"] == "signal" and event["evidence_ids"] == ["DEMO-01"] for event in events
    )

    config.write_text(yaml.safe_dump({**values, "strategy_id": "sp2l"}), encoding="utf-8")
    result = subprocess.run(call, cwd=root, capture_output=True, encoding="utf-8")
    assert result.returncode == 2
    assert "Inactive strategy: SP2L" in result.stderr


def test_cli_paper_account_runs_and_settles_public_feed(
    root: Path, tmp_path: Path, spot, make_bar, monkeypatch, capsys
):
    class MockREST:
        def __init__(self, _):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def latest(self, *_, **__):
            closes = ("101", "100.80", "100.60", "100.40", "100.20")
            return [
                make_bar(index, open_=price, high="101.30", close=price)
                for index, price in enumerate(closes)
            ]

    async def public_candles(*_):
        yield make_bar(5, high="101.30", low="99.95", close="101.20")
        yield make_bar(6, open_="101.20", high="101.50", low="101", close="101.35")
        yield make_bar(7, open_="101.60", high="103", low="100", close="102")

    monkeypatch.setattr("pergold.paper_trader.LBankREST", MockREST)
    monkeypatch.setattr("pergold.paper_trader._poll_candles", public_candles)
    config = tmp_path / "paper.yaml"
    config.write_text(
        yaml.safe_dump(
            {
                "instrument": spot.model_dump(),
                "strategy_id": "synthetic_crossover",
                "research_manifest": str(root / "research/manifest.json"),
                "output_dir": str(tmp_path / "runs"),
                "min_bars": 5,
                "risk": {"initial_balance": "1000", "taker_fee": "0.001"},
            }
        ),
        encoding="utf-8",
    )
    database = str(tmp_path / "accounts.sqlite3")
    assert main(["account", "create", "gold-1000", "--config", str(config), "--db", database]) == 0
    assert Decimal(json.loads(capsys.readouterr().out)["balance"]) == Decimal("1000")

    assert (
        main(
            [
                "paper",
                "--config",
                str(config),
                "--source",
                "rest",
                "--bars",
                "3",
                "--account",
                "gold-1000",
                "--account-db",
                database,
            ]
        )
        == 0
    )
    summary = json.loads(capsys.readouterr().out)
    assert summary["closed_trades"] == 1
    assert not summary["open_position"]
    assert summary["paper_account"]["balance"] == summary["ending_balance"]
    assert "paper_session_end" in (Path(summary["output"]) / "trades.csv").read_text(
        encoding="utf-8"
    )

    assert main(["account", "show", "gold-1000", "--db", database]) == 0
    balance = json.loads(capsys.readouterr().out)
    assert balance["revision"] == 1
    assert balance["sessions"][0]["output"] == summary["output"]

    async def interrupted(*args, **kwargs):
        raise DataError("public feed interrupted")

    monkeypatch.setattr("pergold.cli.live_paper", interrupted)
    assert (
        main(
            [
                "paper",
                "--config",
                str(config),
                "--source",
                "rest",
                "--bars",
                "3",
                "--account",
                "gold-1000",
                "--account-db",
                database,
            ]
        )
        == 1
    )
    assert "public feed interrupted" in capsys.readouterr().err
    assert main(["account", "show", "gold-1000", "--db", database]) == 0
    assert json.loads(capsys.readouterr().out) == balance
