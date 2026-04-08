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
            posted_at   TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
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
    """)
    conn.commit()


# Default chart of accounts for Stark Financial Holdings
_DEFAULT_ACCOUNTS = [
    ("1010", "Cash",                "asset",     "Primary operating cash account"),
    ("1200", "Accounts Receivable", "asset",     "Amounts owed by customers"),
    ("1500", "Equipment",           "asset",     "Machinery and equipment"),
    ("2010", "Accounts Payable",    "liability", "Amounts owed to vendors"),
    ("2500", "Notes Payable",       "liability", "Outstanding loan obligations"),
    ("3000", "Retained Earnings",   "equity",    "Accumulated earnings retained in the business"),
    ("3100", "Common Stock",        "equity",    "Equity contributed by shareholders"),
    ("4000", "Revenue",             "revenue",   "Operating revenue"),
    ("5000", "Operating Expenses",  "expense",   "General operating expenses"),
    ("5100", "Salaries Expense",    "expense",   "Employee compensation"),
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
