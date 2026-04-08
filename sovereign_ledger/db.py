"""SQLite connection, schema initialization, and default account seeding."""

import sqlite3


def get_connection(db_path: str = "ledger.db") -> sqlite3.Connection:
    """
    Open (or create) the SQLite database at db_path.
    Enables WAL journal mode and foreign key enforcement.
    Use ':memory:' for in-memory databases (tests).
    """
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def initialize_schema(conn: sqlite3.Connection) -> None:
    """Create all tables. Safe to call on every startup (IF NOT EXISTS)."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS accounts (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            code        TEXT    NOT NULL UNIQUE,
            name        TEXT    NOT NULL,
            type        TEXT    NOT NULL CHECK(type IN ('asset','liability','equity','revenue','expense')),
            description TEXT    NOT NULL DEFAULT '',
            created_at  TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
        );

        CREATE TABLE IF NOT EXISTS journal_entries (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            entry_date  TEXT    NOT NULL,
            description TEXT    NOT NULL,
            reference   TEXT    NOT NULL DEFAULT '',
            posted_at   TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            chain_hash  TEXT    NOT NULL DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS journal_lines (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            journal_entry_id INTEGER NOT NULL REFERENCES journal_entries(id),
            account_id       INTEGER NOT NULL REFERENCES accounts(id),
            debit            INTEGER NOT NULL DEFAULT 0 CHECK(debit >= 0),
            credit           INTEGER NOT NULL DEFAULT 0 CHECK(credit >= 0),
            memo             TEXT    NOT NULL DEFAULT '',
            CHECK(debit = 0 OR credit = 0)
        );

        CREATE TABLE IF NOT EXISTS crypto_assets (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            code       TEXT    NOT NULL UNIQUE,
            name       TEXT    NOT NULL,
            decimals   INTEGER NOT NULL DEFAULT 8,
            account_id INTEGER NOT NULL REFERENCES accounts(id)
        );

        CREATE TABLE IF NOT EXISTS crypto_lots (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            asset_id         INTEGER NOT NULL REFERENCES crypto_assets(id),
            acquired_date    TEXT    NOT NULL,
            quantity         TEXT    NOT NULL,
            total_cost_cents INTEGER NOT NULL,
            remaining        TEXT    NOT NULL,
            source           TEXT    NOT NULL DEFAULT 'buy',
            journal_entry_id INTEGER REFERENCES journal_entries(id)
        );

        CREATE TABLE IF NOT EXISTS crypto_transactions (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            type                TEXT    NOT NULL CHECK(type IN
                                    ('buy','sell','transfer_in','transfer_out','stake_reward')),
            asset_id            INTEGER NOT NULL REFERENCES crypto_assets(id),
            quantity            TEXT    NOT NULL,
            unit_price_cents    INTEGER NOT NULL DEFAULT 0,
            fee_cents           INTEGER NOT NULL DEFAULT 0,
            proceeds_cents      INTEGER NOT NULL DEFAULT 0,
            cost_basis_cents    INTEGER NOT NULL DEFAULT 0,
            realized_gain_cents INTEGER NOT NULL DEFAULT 0,
            tx_date             TEXT    NOT NULL,
            journal_entry_id    INTEGER REFERENCES journal_entries(id),
            notes               TEXT    NOT NULL DEFAULT ''
        );
    """)

    # Migration: add chain_hash to databases created before this column existed.
    cols = {r[1] for r in conn.execute("PRAGMA table_info(journal_entries)").fetchall()}
    if "chain_hash" not in cols:
        conn.execute(
            "ALTER TABLE journal_entries ADD COLUMN chain_hash TEXT NOT NULL DEFAULT ''"
        )
        conn.commit()


# Default chart of accounts for Stark Financial Holdings
_DEFAULT_ACCOUNTS = [
    ("1010", "Cash",                  "asset",     "Primary operating cash account"),
    ("1200", "Accounts Receivable",   "asset",     "Amounts owed by customers"),
    ("1300", "Digital Assets",        "asset",     "Cryptocurrency and digital asset holdings"),
    ("1500", "Equipment",             "asset",     "Machinery and equipment"),
    ("2010", "Accounts Payable",      "liability", "Amounts owed to vendors"),
    ("2500", "Notes Payable",         "liability", "Outstanding loan obligations"),
    ("3000", "Retained Earnings",     "equity",    "Accumulated earnings retained in the business"),
    ("3100", "Common Stock",          "equity",    "Equity contributed by shareholders"),
    ("3200", "Crypto Contributions",  "equity",    "Digital assets contributed from external wallets"),
    ("4000", "Revenue",               "revenue",   "Operating revenue"),
    ("4100", "Staking Income",        "revenue",   "Income from proof-of-stake activities"),
    ("4200", "Realized Gains",        "revenue",   "Realized gains on disposal of digital assets"),
    ("5000", "Operating Expenses",    "expense",   "General operating expenses"),
    ("5100", "Salaries Expense",      "expense",   "Employee compensation"),
    ("5200", "Realized Losses",       "expense",   "Realized losses on disposal of digital assets"),
    ("5300", "Transaction Fees",      "expense",   "Blockchain network fees and exchange commissions"),
]

# Crypto accounts that may be absent from pre-existing databases
_CRYPTO_ACCOUNTS = [
    ("1300", "Digital Assets",        "asset",     "Cryptocurrency and digital asset holdings"),
    ("3200", "Crypto Contributions",  "equity",    "Digital assets contributed from external wallets"),
    ("4100", "Staking Income",        "revenue",   "Income from proof-of-stake activities"),
    ("4200", "Realized Gains",        "revenue",   "Realized gains on disposal of digital assets"),
    ("5200", "Realized Losses",       "expense",   "Realized losses on disposal of digital assets"),
    ("5300", "Transaction Fees",      "expense",   "Blockchain network fees and exchange commissions"),
]


def seed_chart_of_accounts(conn: sqlite3.Connection) -> None:
    """Insert default accounts if the accounts table is empty. Idempotent."""
    row = conn.execute("SELECT COUNT(*) AS cnt FROM accounts").fetchone()
    if row["cnt"] > 0:
        return
    conn.executemany(
        "INSERT INTO accounts (code, name, type, description) VALUES (?, ?, ?, ?)",
        _DEFAULT_ACCOUNTS,
    )
    conn.commit()


def ensure_crypto_accounts(conn: sqlite3.Connection) -> None:
    """
    Insert crypto-specific accounts that may be missing from pre-existing databases.
    Skips any account code that already exists. Idempotent.
    """
    for code, name, type_, desc in _CRYPTO_ACCOUNTS:
        exists = conn.execute(
            "SELECT 1 FROM accounts WHERE code = ?", (code,)
        ).fetchone()
        if exists is None:
            conn.execute(
                "INSERT INTO accounts (code, name, type, description) VALUES (?, ?, ?, ?)",
                (code, name, type_, desc),
            )
    conn.commit()
