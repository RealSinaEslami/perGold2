from decimal import Decimal

import pytest

from pergold.config import RiskSettings
from pergold.market_data import DataError
from pergold.paper_accounts import PaperAccountStore
from pergold.risk_engine import RiskEngine
from pergold.strategy import Entry, Side


def settled_metrics(start: str, end: str) -> dict:
    return {
        "start_balance": Decimal(start),
        "ending_balance": Decimal(end),
        "ending_equity": Decimal(end),
        "open_position": False,
        "closed_trades": 1,
        "total_fees": Decimal("0.50"),
        "net_funding": Decimal("0"),
    }


def test_paper_account_persists_balance_and_rejects_repeated_settlement(tmp_path, spot):
    database = tmp_path / "accounts.sqlite3"
    store = PaperAccountStore(database)
    original = store.create("gold-1000", spot, Decimal("1000"), "USDT")
    assert original.balance == original.initial_balance == Decimal("1000")
    assert original.revision == 0
    with pytest.raises(DataError, match="already exists"):
        store.create(original.id, spot, Decimal("1000"), "USDT")

    first = store.settle(original, tmp_path / "run-one", settled_metrics("1000", "996.50"))
    assert first.balance == Decimal("996.50")
    assert first.revision == 1
    with pytest.raises(DataError, match="account changed"):
        store.settle(original, tmp_path / "concurrent-run", settled_metrics("1000", "1001"))
    with pytest.raises(DataError, match="already recorded"):
        store.settle(first, tmp_path / "run-one", settled_metrics("996.50", "997"))

    second = store.settle(first, tmp_path / "run-two", settled_metrics("996.50", "997"))
    reopened, sessions = PaperAccountStore(database).history("gold-1000")
    assert reopened == second
    assert reopened.balance == Decimal("997")
    assert reopened.initial_balance == Decimal("1000")
    assert [row["revision"] for row in sessions] == [2, 1]
    assert sessions[0]["start_balance"] == "996.50"
    assert sessions[1]["ending_balance"] == "996.50"


def test_unsettled_or_wrong_account_session_leaves_balance_unchanged(tmp_path, spot):
    store = PaperAccountStore(tmp_path / "accounts.sqlite3")
    with pytest.raises(DataError, match="quote currency USD"):
        store.create("wrong-quote", spot, Decimal("1000"), "USD")

    account = store.create("gold-1000", spot, Decimal("1000"), "USDT")
    with pytest.raises(DataError, match="belongs to"):
        account.check_instrument(spot.model_copy(update={"symbol": "paxg_usdt"}))
    with pytest.raises(DataError, match="opening balance"):
        store.settle(account, tmp_path / "wrong-start", settled_metrics("900", "890"))
    with pytest.raises(DataError, match="settle the paper position"):
        store.settle(
            account,
            tmp_path / "open-risk",
            {**settled_metrics("1000", "998"), "open_position": True},
        )
    assert store.history(account.id) == (account, [])


def test_scheduled_paper_settlement_uses_final_open_and_cancels_pending(spot, make_bar):
    entry = Entry(Side.LONG, Decimal(2), Decimal("0.01"))
    engine = RiskEngine(RiskSettings(taker_fee="0.001", spread_bps=4, slippage_bps=3), spot)
    engine.submit(entry, make_bar(0))
    engine.process_bar(make_bar(1, low="99.5"))
    assert engine.position is not None
    closing_bar = make_bar(2, open_="101", high="105", low="97")
    engine.process_bar(closing_bar, settle_at_open=True)

    trade = engine.trades[0]
    assert trade.reason == "paper_session_end"
    assert trade.closed_at == closing_bar.open_time
    assert trade.exit == Decimal("100.94")
    assert engine.position is None and engine.pending is None

    engine.submit(entry, closing_bar)
    engine.process_bar(make_bar(3, low="99.5"), settle_at_open=True)
    assert engine.position is None and engine.pending is None
    assert engine.trades == [trade]
