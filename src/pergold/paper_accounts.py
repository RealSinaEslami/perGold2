import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from .config import Instrument
from .market_data import UTC, DataError

DEFAULT_ACCOUNT_DB = Path("runs/paper-accounts.sqlite3")

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    id TEXT PRIMARY KEY NOT NULL,
    market TEXT NOT NULL,
    symbol TEXT NOT NULL,
    currency TEXT NOT NULL,
    initial_balance TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    account_id TEXT NOT NULL REFERENCES accounts(id),
    revision INTEGER NOT NULL,
    output TEXT NOT NULL UNIQUE,
    settled_at TEXT NOT NULL,
    start_balance TEXT NOT NULL,
    ending_balance TEXT NOT NULL,
    closed_trades INTEGER NOT NULL,
    total_fees TEXT NOT NULL,
    net_funding TEXT NOT NULL,
    PRIMARY KEY (account_id, revision)
);
"""

ACCOUNT_QUERY = """
SELECT a.*, COALESCE(s.ending_balance, a.initial_balance) AS balance,
       COALESCE(s.revision, 0) AS revision
FROM accounts AS a
LEFT JOIN sessions AS s ON s.account_id = a.id
WHERE a.id = ?
ORDER BY s.revision DESC
LIMIT 1
"""


@dataclass(frozen=True)
class PaperAccount:
    id: str
    market: str
    symbol: str
    currency: str
    initial_balance: Decimal
    balance: Decimal
    revision: int
    created_at: str

    def check_instrument(self, instrument: Instrument) -> None:
        if (instrument.market, instrument.symbol.casefold()) != (
            self.market,
            self.symbol.casefold(),
        ):
            raise DataError(f"paper account {self.id} belongs to {self.market} {self.symbol}")


class PaperAccountStore:
    """Keep opening balances and settled paper sessions in a local ledger."""

    def __init__(self, path: Path = DEFAULT_ACCOUNT_DB) -> None:
        self.path = path.resolve()

    def _connect(self, *, create: bool = False) -> sqlite3.Connection:
        if create:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        uri = f"{self.path.as_uri()}?mode={'rwc' if create else 'rw'}"
        database = sqlite3.connect(uri, uri=True)
        database.row_factory = sqlite3.Row
        database.execute("PRAGMA foreign_keys = ON")
        return database

    @staticmethod
    def _read(database: sqlite3.Connection, account_id: str) -> PaperAccount:
        row = database.execute(ACCOUNT_QUERY, (account_id,)).fetchone()
        if row is None:
            raise DataError(f"paper account not found: {account_id}")
        values = dict(row)
        values["initial_balance"] = Decimal(values["initial_balance"])
        values["balance"] = Decimal(values["balance"])
        return PaperAccount(**values)

    def create(
        self,
        account_id: str,
        instrument: Instrument,
        balance: Decimal,
        currency: str,
    ) -> PaperAccount:
        quote = currency.upper()
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}", account_id):
            raise DataError(
                "paper account ID must contain 1–48 letters, digits, hyphens or underscores"
            )
        if instrument.market == "reference" or not re.fullmatch(r"[A-Z][A-Z0-9]{1,11}", quote):
            raise DataError("create a paper account with an exchange symbol and its quote currency")
        symbol = instrument.symbol.upper()
        if not symbol.endswith(quote) or len(symbol) == len(quote):
            raise DataError(f"quote currency {quote} does not match symbol {instrument.symbol}")
        if not balance.is_finite() or balance <= 0:
            raise DataError("opening balance must be positive and finite")

        with closing(self._connect(create=True)) as database, database:
            database.executescript(SCHEMA)
            inserted = database.execute(
                "INSERT INTO accounts VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO NOTHING",
                (
                    account_id,
                    instrument.market,
                    instrument.symbol,
                    quote,
                    str(balance),
                    datetime.now(UTC).isoformat(),
                ),
            )
            if inserted.rowcount != 1:
                raise DataError(f"paper account already exists: {account_id}")
            return self._read(database, account_id)

    def get(self, account_id: str) -> PaperAccount:
        with closing(self._connect()) as database:
            return self._read(database, account_id)

    def history(self, account_id: str) -> tuple[PaperAccount, list[dict[str, Any]]]:
        with closing(self._connect()) as database:
            database.execute("BEGIN")
            account = self._read(database, account_id)
            rows = database.execute(
                "SELECT revision, output, settled_at, start_balance, ending_balance, "
                "closed_trades, total_fees, net_funding FROM sessions "
                "WHERE account_id = ? ORDER BY revision DESC",
                (account_id,),
            ).fetchall()
            return account, [dict(row) for row in rows]

    def settle(self, account: PaperAccount, output: Path, metrics: dict[str, Any]) -> PaperAccount:
        if metrics["start_balance"] != account.balance:
            raise DataError("paper session opening balance does not match the account")
        balance = metrics["ending_balance"]
        if not isinstance(balance, Decimal) or not balance.is_finite():
            raise DataError("paper session ending balance must be a finite Decimal")
        if metrics["open_position"] or metrics["ending_equity"] != balance:
            raise DataError("settle the paper position before recording the session")
        with closing(self._connect()) as database, database:
            try:
                database.execute(
                    "INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        account.id,
                        account.revision + 1,
                        str(output.resolve()),
                        datetime.now(UTC).isoformat(),
                        str(account.balance),
                        str(balance),
                        metrics["closed_trades"],
                        str(metrics["total_fees"]),
                        str(metrics["net_funding"]),
                    ),
                )
            except sqlite3.IntegrityError as error:
                raise DataError(
                    f"paper session already recorded or account changed during the run: {account.id}"
                ) from error
            return self._read(database, account.id)
