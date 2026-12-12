import argparse
import asyncio
import csv
import json
import platform
import sqlite3
import sys
from contextlib import aclosing
from dataclasses import asdict, fields
from datetime import datetime
from importlib.metadata import distributions
from pathlib import Path
from typing import Any
from uuid import uuid4

from .backtester import EquityPoint, SimulationResult, run_backtest
from .config import Instrument, load_config
from .dashboard import DEFAULT_DASHBOARD_CONFIG, serve_dashboard
from .data_adapter import LBankREST, RawArchive
from .logging_utils import EventLog, json_text, sha256_file, write_json
from .market_data import UTC, DataError, candle_frame, gap_between, parse_time, read_candles
from .media_review import inspect_media, read_cues
from .neural_signal import DEFAULT_SIGNAL_MODEL
from .paper_accounts import DEFAULT_ACCOUNT_DB, PaperAccountStore
from .paper_trader import live_paper, replay
from .research import Evidence, Manifest, ResearchBundle, SpecFile
from .risk_engine import Trade
from .strategy import InactiveStrategy, StrategyRegistry
from .time_windows import TIME_PRIORITY_EVIDENCE, GoldTimeMap, setup_priority
from .ws_adapter import LBankWS


def _run_dir(root: Path, label: str) -> Path:
    directory = root / f"{label}-{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{uuid4().hex[:8]}"
    directory.mkdir(parents=True, exist_ok=False)
    return directory


def _csv(path: Path, columns: list[str], rows: list[dict[str, Any]]) -> None:
    with path.open("x", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def _record_result(directory: Path, result: SimulationResult) -> None:
    _csv(
        directory / "trades.csv",
        [f.name for f in fields(Trade)],
        [asdict(t) for t in result.trades],
    )
    _csv(
        directory / "equity.csv",
        [f.name for f in fields(EquityPoint)],
        [asdict(p) for p in result.equity],
    )
    write_json(directory / "metrics.json", result.metrics)


def _simulate(args: argparse.Namespace) -> None:
    config = load_config(args.config)
    bundle = ResearchBundle(config.research_manifest)
    strategy = StrategyRegistry(bundle).build(config.strategy_id)
    spec = bundle.specs[config.strategy_id]
    source = getattr(args, "source", "replay")
    store = None
    account = None
    account_id = getattr(args, "account", None)
    if account_id is not None:
        if source == "replay":
            raise DataError("a paper account session requires --source rest or --source ws")
        if args.bars < 2:
            raise DataError(
                "a paper account session needs a trading candle and a settlement candle"
            )
        store = PaperAccountStore(args.account_db)
        account = store.get(account_id)
        account.check_instrument(config.instrument)
        if account.balance <= 0:
            raise DataError(f"paper account has no remaining balance: {account.id}")
        risk = config.risk.model_copy(update={"initial_balance": account.balance})
        config = config.model_copy(update={"risk": risk})
    directory = _run_dir(config.output_dir, args.command)
    log = EventLog(directory / "events.jsonl", spec.id, spec.evidence_ids)
    files = [args.config, bundle.path, bundle.spec_path, bundle.ledger_path]
    if config.candles is not None and source != "rest":
        files.append(config.candles)
    if config.funding is not None and config.funding.file is not None:
        if source != "replay" or config.funding.mode == "required":
            files.append(config.funding.file)
    log.emit("run_started", mode=args.command, source=source, strategy_kind=spec.kind)
    if config.funding is not None and config.funding.mode == "ignore":
        log.emit("funding_ignored")
    try:
        provenance = {
            "mode": args.command,
            "source": source,
            "strategy_kind": spec.kind,
            "config": config.model_dump(mode="json"),
            "arguments": {
                key: getattr(args, key)
                for key in ("bars", "poll_seconds", "max_seconds")
                if hasattr(args, key)
            },
            "inputs": [
                {"path": str(path.resolve()), "sha256": sha256_file(path)} for path in files
            ],
            "code": {
                path.name: sha256_file(path) for path in sorted(Path(__file__).parent.glob("*.py"))
            },
            "python": platform.python_version(),
            "packages": dict(sorted((d.metadata["Name"], d.version) for d in distributions())),
        }
        if account is not None:
            provenance["paper_account"] = asdict(account)
        write_json(directory / "run.json", provenance)
        if source == "replay":
            if config.candles is None:
                raise DataError("candles CSV must be specified for offline replay")
            candles = read_candles(config.candles, config.instrument)
            runner = run_backtest if args.command == "backtest" else replay
            result = runner(candles, config, strategy, log)
        else:
            result = asyncio.run(
                live_paper(
                    config,
                    strategy,
                    source,
                    directory / "raw",
                    log,
                    bars=args.bars,
                    poll_seconds=args.poll_seconds,
                    max_seconds=args.max_seconds,
                    settle_session=account is not None,
                )
            )
        _record_result(directory, result)
        if account is not None:
            assert store is not None
            account = store.settle(account, directory, result.metrics)
    except (ValueError, OSError, ArithmeticError, KeyError, sqlite3.Error) as error:
        log.emit("run_failed", reason=str(error))
        raise DataError(f"{error} | logs: {directory.resolve()}") from error
    details = {}
    if account is not None:
        details["paper_account"] = asdict(account)
        log.emit(
            "paper_account_settled",
            account_id=account.id,
            revision=account.revision,
            balance=account.balance,
            currency=account.currency,
        )
    print(
        json_text(
            {
                "strategy": spec.id,
                "kind": spec.kind,
                **result.metrics,
                **details,
                "output": str(directory.resolve()),
            }
        )
    )


def _account(args: argparse.Namespace) -> None:
    store = PaperAccountStore(args.db)
    if args.action == "create":
        config = load_config(args.config)
        account = store.create(
            args.id, config.instrument, config.risk.initial_balance, args.currency
        )
        sessions = []
    else:
        account, sessions = store.history(args.id)
    print(json_text({**asdict(account), "sessions": sessions, "db": str(store.path)}))


def _research(args: argparse.Namespace) -> None:
    if args.schema:
        models = {"manifest": Manifest, "specs": SpecFile, "evidence": Evidence}
        print(json.dumps(models[args.schema].model_json_schema(), ensure_ascii=False, indent=2))
        return
    bundle = ResearchBundle(args.manifest)
    print(
        json_text(
            {
                "reviewed_on": bundle.manifest.reviewed_on.isoformat(),
                "sources": len(bundle.sources),
                "evidence_items": len(bundle.evidence),
                "strategies": [
                    {
                        "id": spec.id,
                        "name": spec.name,
                        "kind": spec.kind,
                        "status": spec.status,
                        "reason_fa": spec.reason_fa,
                    }
                    for spec in bundle.specs.values()
                ],
            }
        )
    )


def _instrument(args: argparse.Namespace, *, ws: bool = False) -> Instrument:
    if not args.symbol:
        raise ValueError(f"{args.kind} requires --symbol")
    default = "last" if ws or args.market == "spot" else "mark"
    return Instrument(
        market=args.market,
        symbol=args.symbol,
        interval=args.interval,
        price_basis=getattr(args, "basis", None) or default,
    )


def _market(args: argparse.Namespace) -> None:
    if bool(args.start) != bool(args.end):
        raise ValueError("use both --start and --end")
    if args.kind == "funding" and (args.market != "linear" or not args.start):
        raise ValueError("funding needs a linear market and a start/end range")
    if args.golds and args.kind != "symbols":
        raise ValueError("--golds applies to symbols")
    times = (parse_time(args.start), parse_time(args.end)) if args.start else None
    instrument = None if args.kind == "symbols" else _instrument(args)
    directory = _run_dir(args.output, args.kind)
    with LBankREST(RawArchive(directory / "raw")) as api:
        if args.kind == "symbols":
            table = api.symbols(args.market, args.symbol)
            if args.golds and not table.empty:
                table = table[table["baseCoin"].str.upper().isin({"GOLD", "XAU", "XAUT", "PAXG"})]
        elif args.kind == "funding":
            assert times is not None
            events = api.funding_history(args.symbol, *times)
            rows = [{"symbol": args.symbol, **asdict(event)} for event in events]
            output = directory / "funding.csv"
            _csv(output, ["symbol", "timestamp", "rate", "mark_price"], rows)
            print(json_text({"rows": len(rows), "file": str(output.resolve())}))
            return
        elif args.kind == "kline":
            assert instrument is not None
            limit = args.limit if args.limit is not None else (1000 if times else 100)
            candles = (
                api.history(instrument, *times, page_size=limit)
                if times
                else api.latest(instrument, limit)
            )
            table = candle_frame(candles, instrument)
            gaps = [
                asdict(gap)
                for left, right in zip(candles, candles[1:], strict=False)
                if (gap := gap_between(left, right, instrument.duration)) is not None
            ]
            write_json(
                directory / "coverage.json",
                {
                    "instrument": instrument.model_dump(),
                    "requested": times,
                    "observed_open": candles[0].open_time if candles else None,
                    "observed_close": candles[-1].close_time if candles else None,
                    "gaps_between_rows": gaps,
                    "rows": len(candles),
                },
            )
        elif args.kind == "trades":
            table = api.trades(
                args.market, args.symbol, args.limit if args.limit is not None else 100
            )
        elif args.kind == "depth":
            table = api.depth(args.market, args.symbol, args.limit if args.limit is not None else 5)
        else:
            table = api.tickers(args.market, args.symbol)
    output = directory / f"{args.kind}.csv"
    table.to_csv(output, index=False, mode="x", encoding="utf-8")
    print(json_text({"rows": len(table), "file": str(output.resolve())}))


async def _collect_ws(args: argparse.Namespace, directory: Path) -> int:
    instrument = _instrument(args, ws=True)
    socket = LBankWS(
        instrument,
        tuple(args.topics),
        archive=RawArchive(directory / "raw"),
        log=EventLog(directory / "events.jsonl"),
    )
    count = 0
    deadline = asyncio.get_running_loop().time() + args.max_seconds
    with (directory / "messages.jsonl").open("x", encoding="utf-8", newline="\n") as file:
        async with aclosing(socket.messages()) as messages:
            while count < args.messages:
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    break
                try:
                    message = await asyncio.wait_for(anext(messages), remaining)
                except asyncio.TimeoutError:
                    break
                file.write(json_text(asdict(message)) + "\n")
                count += 1
    return count


def _capture(args: argparse.Namespace) -> None:
    if args.messages < 1 or args.max_seconds <= 0:
        raise ValueError("WS capture needs positive message and time limits")
    directory = _run_dir(args.output, "ws")
    received = asyncio.run(_collect_ws(args, directory))
    print(
        json_text(
            {"messages": received, "requested": args.messages, "output": str(directory.resolve())}
        )
    )
    if received < args.messages:
        raise DataError("WS capture reached its time limit")


def _media(args: argparse.Namespace) -> None:
    result = inspect_media(
        args.input,
        args.output,
        source_id=args.source_id,
        start=args.start,
        end=args.end,
        step=args.step,
        offset=args.offset,
        captions=args.captions,
        asr_model=args.asr,
        device=args.device,
        ocr_lang=args.ocr,
        ocr_backend=args.ocr_backend,
        tesseract=args.tesseract,
        ocr_crop=tuple(args.ocr_crop) if args.ocr_crop else None,
    )
    print(
        json_text(
            {
                "frames": len(result["frames"]),
                "audio_available": result["audio_available"],
                "index": str((args.output / "index.json").resolve()),
            }
        )
    )


def _transcript(args: argparse.Namespace) -> None:
    if args.offset < 0:
        raise ValueError("transcript offset must be nonnegative")
    cues = read_cues(args.input, args.offset)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    write_json(
        args.output,
        {
            "source_id": args.source_id,
            "input_sha256": sha256_file(args.input),
            "cues": [asdict(cue) for cue in cues],
        },
    )
    print(json_text({"cues": len(cues), "file": str(args.output.resolve())}))


def _time_window(args: argparse.Namespace) -> None:
    schedule = GoldTimeMap.load(args.map)
    print(json_text(schedule.lookup(parse_time(args.at), args.broker_zone)))


def _time_priority(args: argparse.Namespace) -> None:
    priority = setup_priority(
        time_match=args.time_match,
        level_match=args.level_match,
        price_trigger=args.price_trigger,
    )
    print(json_text({"priority": priority, "evidence_id": TIME_PRIORITY_EVIDENCE}))


def _dashboard(args: argparse.Namespace) -> None:
    serve_dashboard(args.runs, args.port, args.config, args.account_db, args.model)


def _train_neural(args: argparse.Namespace) -> None:
    from .train_signal import train_signal_models

    report = train_signal_models(load_config(args.config), args.data_dir, args.output)
    print(
        json_text(
            {
                "output": str(args.output.resolve()),
                "holdout": {
                    interval: result["holdout"] for interval, result in report["intervals"].items()
                },
            }
        )
    )


def _market_flags(command: argparse.ArgumentParser) -> None:
    command.add_argument("--market", choices=["spot", "linear"], default="spot")
    command.add_argument("--symbol")
    command.add_argument("--interval", default="1m")
    command.add_argument("--output", type=Path, default=Path("runs/market"))


def _input_flags(command: argparse.ArgumentParser) -> None:
    command.add_argument("--input", type=Path, required=True)
    command.add_argument("--output", type=Path, required=True)
    command.add_argument("--source-id", required=True)
    command.add_argument("--offset", type=float, default=0.0)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pergold", description="Gold research and paper simulation"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    dashboard = commands.add_parser("ui", help="open the live market and backtest dashboard")
    dashboard.add_argument("--runs", type=Path, default=Path("runs"))
    dashboard.add_argument("--port", type=int, default=8765)
    dashboard.add_argument("--config", type=Path, default=DEFAULT_DASHBOARD_CONFIG)
    dashboard.add_argument("--account-db", type=Path, default=DEFAULT_ACCOUNT_DB)
    dashboard.add_argument("--model", type=Path, default=DEFAULT_SIGNAL_MODEL)
    dashboard.set_defaults(run=_dashboard)
    train = commands.add_parser(
        "train-neural", help="train and test the crossover filter with saved market data"
    )
    train.add_argument("--config", type=Path, default=DEFAULT_DASHBOARD_CONFIG)
    train.add_argument("--data-dir", type=Path, default=DEFAULT_SIGNAL_MODEL.parent / "market")
    train.add_argument("--output", type=Path, default=DEFAULT_SIGNAL_MODEL.parent)
    train.set_defaults(run=_train_neural)
    research = commands.add_parser("research", help="validate and inspect the research manifest")
    research.add_argument("--manifest", type=Path, default=Path("research/manifest.json"))
    research.add_argument("--schema", choices=["manifest", "specs", "evidence"])
    research.set_defaults(run=_research)
    for mode in ("backtest", "paper"):
        simulation = commands.add_parser(mode, help=f"run {mode} simulation")
        simulation.add_argument("--config", type=Path, default=Path("config.yaml"))
        simulation.set_defaults(run=_simulate)
        if mode == "paper":
            simulation.add_argument("--source", choices=["replay", "rest", "ws"], default="replay")
            simulation.add_argument("--bars", type=int, default=20)
            simulation.add_argument("--poll-seconds", type=float, default=5)
            simulation.add_argument("--max-seconds", type=float, default=1800)
            simulation.add_argument(
                "--account", help="record the public-feed session on a paper account"
            )
            simulation.add_argument("--account-db", type=Path, default=DEFAULT_ACCOUNT_DB)
    account = commands.add_parser("account", help="create or inspect a local paper account")
    account_actions = account.add_subparsers(dest="action", required=True)
    create = account_actions.add_parser(
        "create", help="create a paper account from a configuration"
    )
    create.add_argument("--config", type=Path, required=True)
    create.add_argument("--currency", default="USDT")
    show = account_actions.add_parser("show", help="show the balance and settled sessions")
    for action in (create, show):
        action.add_argument("id")
        action.add_argument("--db", type=Path, default=DEFAULT_ACCOUNT_DB)
        action.set_defaults(run=_account)
    market = commands.add_parser("market", help="fetch public REST market data")
    market.add_argument(
        "kind", choices=["symbols", "kline", "depth", "trades", "tickers", "funding"]
    )
    _market_flags(market)
    market.add_argument("--basis", choices=["last", "mark", "index"])
    market.add_argument("--start", help="inclusive ISO time with offset")
    market.add_argument("--end", help="exclusive ISO time with offset")
    market.add_argument("--limit", type=int)
    market.add_argument("--golds", action="store_true", help="list only gold-related symbols")
    market.set_defaults(run=_market)
    capture = commands.add_parser("market-ws", help="capture public websocket data")
    _market_flags(capture)
    capture.add_argument(
        "--topics",
        nargs="+",
        choices=["kline", "trade", "depth", "tick"],
        default=["kline", "trade", "depth"],
    )
    capture.add_argument("--messages", type=int, default=12)
    capture.add_argument("--max-seconds", type=float, default=40)
    capture.set_defaults(run=_capture, kind="market-ws")
    schedule = commands.add_parser("time-window", help="look up a documented XAUUSD window")
    schedule.add_argument("--at", required=True, help="ISO timestamp with offset")
    schedule.add_argument("--map", type=Path, default=Path("research/gold_windows.json"))
    schedule.add_argument("--broker-zone")
    schedule.set_defaults(run=_time_window)
    priority = commands.add_parser(
        "time-priority", help="rank a supplied setup using the documented time rules"
    )
    priority.add_argument("--time-match", action="store_true")
    priority.add_argument("--level-match", action="store_true")
    priority.add_argument("--price-trigger", action="store_true")
    priority.set_defaults(run=_time_priority)
    media = commands.add_parser("media", help="align reviewed local video frames and captions")
    _input_flags(media)
    media.add_argument("--start", type=float, default=0)
    media.add_argument("--end", type=float)
    media.add_argument("--step", type=float, default=30)
    media.add_argument("--captions", type=Path)
    media.add_argument("--asr", help="faster-whisper model name or existing local model directory")
    media.add_argument("--device", choices=["cpu", "cuda"], default="cpu")
    media.add_argument("--ocr", help="language code(s), e.g. eng+fas or en-US with Windows OCR")
    media.add_argument("--ocr-backend", choices=["tesseract", "windows"], default="tesseract")
    media.add_argument("--tesseract", help="optional path to Tesseract executable")
    media.add_argument("--ocr-crop", type=int, nargs=4, metavar=("LEFT", "TOP", "RIGHT", "BOTTOM"))
    media.set_defaults(run=_media)
    transcript = commands.add_parser("transcript", help="index a provided timestamped transcript")
    _input_flags(transcript)
    transcript.set_defaults(run=_transcript)
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    args = _parser().parse_args(argv)
    try:
        args.run(args)
    except InactiveStrategy as error:
        print(f"Inactive strategy: {error}", file=sys.stderr)
        return 2
    except ImportError as error:
        print(
            f"Missing dependency: {error}. For media use pip install -e .[media]", file=sys.stderr
        )
        return 1
    except (ValueError, OSError, ArithmeticError, KeyError, RuntimeError, sqlite3.Error) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Interrupted", file=sys.stderr)
        return 130
    return 0
