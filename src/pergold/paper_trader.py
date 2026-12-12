import asyncio
from collections.abc import AsyncIterator, Iterable
from contextlib import aclosing
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

from .backtester import Simulation, SimulationResult
from .config import RunConfig
from .data_adapter import ExchangeError, LBankREST, RawArchive
from .funding import FundingBook, read_funding
from .logging_utils import EventLog
from .market_data import UTC, Candle, DataError, normalize_candles, read_candles
from .strategy import Strategy
from .ws_adapter import LBankWS, closed_candle


def replay(
    candles: Iterable[Candle], config: RunConfig, strategy: Strategy, log: EventLog | None = None
) -> SimulationResult:
    simulation = Simulation(config, strategy, log)
    for candle in normalize_candles(candles, config.instrument.duration):
        simulation.step(candle)
    return simulation.finish()


async def _poll_candles(
    exchange: LBankREST,
    config: RunConfig,
    after: datetime,
    poll_seconds: float,
    log: EventLog,
) -> AsyncIterator[Candle]:
    if not 0 < poll_seconds:
        raise ValueError("poll_seconds must be positive")
    previous = after
    failures = 0
    while True:
        try:
            bars = await asyncio.to_thread(exchange.latest, config.instrument, 100)
            failures = 0
        except ExchangeError as error:
            failures += 1
            log.emit("rest_poll_error", attempt=failures, reason=str(error))
            if failures >= 3:
                raise
            await asyncio.sleep(min(2**failures, 10))
            continue
        received = datetime.now(UTC)
        for row in bars:
            if row.open_time > previous:
                previous = row.open_time
                yield replace(row, available_at=max(row.close_time, received))
        await asyncio.sleep(poll_seconds)


async def _ws_candles(client: LBankWS) -> AsyncIterator[Candle]:
    async with aclosing(client.messages()) as messages:
        async for message in messages:
            row = closed_candle(message, client.instrument)
            if row is not None:
                yield row


async def live_paper(
    config: RunConfig,
    strategy: Strategy,
    source: str,
    raw_dir: Path,
    log: EventLog,
    *,
    bars: int,
    poll_seconds: float,
    max_seconds: float,
    settle_session: bool = False,
) -> SimulationResult:
    if source not in {"rest", "ws"}:
        raise ValueError("paper source must be rest or ws")
    if bars < 1 or max_seconds <= 0:
        raise ValueError("live paper needs positive bar and time limits")
    funding = None
    if config.funding is not None:
        funding_file = config.funding.file
        events = (
            read_funding(funding_file, config.instrument.symbol)
            if config.funding.mode == "required" and funding_file
            else []
        )
        funding = FundingBook(config.funding, config.instrument, events)
    simulation = Simulation(config, strategy, log, funding)
    archive = RawArchive(raw_dir)
    started = datetime.now(UTC)
    with LBankREST(archive) as rest:
        last_warm: datetime | None = None
        if source == "rest":
            warm_count = min(max(config.min_bars, strategy.warmup_bars), 999)
            warm_bars = await asyncio.to_thread(
                rest.latest, config.instrument, warm_count, now=started
            )
            if not warm_bars:
                raise DataError("no closed candles to warm up from public REST")
            for candle in warm_bars:
                simulation.step(candle, warmup=True)
            last_warm = warm_bars[-1].open_time
            feed = _poll_candles(rest, config, last_warm, poll_seconds, log)
        else:
            if config.candles is not None:
                warm_bars = read_candles(config.candles, config.instrument)
                for candle in warm_bars:
                    if candle.close_time > started or candle.available_at > started:
                        raise DataError("WS warmup includes candles unavailable at session start")
                    simulation.step(candle, warmup=True)
                if warm_bars:
                    last_warm = warm_bars[-1].open_time
            feed = _ws_candles(LBankWS(config.instrument, ("kline",), archive=archive, log=log))

        seen = 0
        previous = last_warm
        deadline = asyncio.get_running_loop().time() + max_seconds
        async with aclosing(feed):
            while seen < bars:
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise DataError(f"public paper session timed out after {seen} live candles")
                try:
                    candle = await asyncio.wait_for(anext(feed), remaining)
                except asyncio.TimeoutError as error:
                    raise DataError(
                        f"public paper session timed out after {seen} live candles"
                    ) from error
                if previous is not None and candle.open_time <= previous:
                    if (
                        candle.open_time == previous
                        and simulation.previous is not None
                        and replace(candle, available_at=simulation.previous.available_at)
                        != simulation.previous
                    ):
                        raise DataError(
                            f"conflicting duplicate live candle at {previous.isoformat()}"
                        )
                    continue
                if (
                    funding is not None
                    and funding.is_due(candle)
                    and candle.open_time not in funding.events
                ):
                    end = candle.open_time + timedelta(milliseconds=1)
                    for event in await asyncio.to_thread(
                        rest.funding_history, config.instrument.symbol, candle.open_time, end
                    ):
                        funding.add(event)
                simulation.step(candle, settle_at_open=settle_session and seen + 1 == bars)
                previous = candle.open_time
                seen += 1
    return simulation.finish()
