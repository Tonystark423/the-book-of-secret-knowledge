"""Core business logic: accounts, journal entries, and balance calculations."""

import sqlite3
from datetime import date

from .integrity import compute_entry_hash, GENESIS_HASH
from .models import (
    Account,
    JournalEntry,
    JournalLine,
    VALID_ACCOUNT_TYPES,
    DEBIT_NORMAL,
)


class LedgerError(Exception):
    """Raised for all business-rule violations."""


class Ledger:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    # ------------------------------------------------------------------
    # Account management
    # ------------------------------------------------------------------

    def create_account(
        self,
        code: str,
        name: str,
        type_: str,
        description: str = "",
    ) -> Account:
        """
        Insert a new account. Raises LedgerError if code already exists or
        type_ is not one of the five valid types. Returns the Account with id set.
        """
        if type_ not in VALID_ACCOUNT_TYPES:
            raise LedgerError(
                f"Invalid account type '{type_}'. "
                f"Must be one of: {', '.join(sorted(VALID_ACCOUNT_TYPES))}"
            )
        try:
            cur = self.conn.execute(
                "INSERT INTO accounts (code, name, type, description) VALUES (?, ?, ?, ?)",
                (code, name, type_, description),
            )
            self.conn.commit()
        except sqlite3.IntegrityError:
            raise LedgerError(f"Account with code '{code}' already exists")
        row = self.conn.execute(
            "SELECT * FROM accounts WHERE id = ?", (cur.lastrowid,)
        ).fetchone()
        return _account_from_row(row)

    def get_account(self, code: str) -> Account:
        """Fetch by code. Raises KeyError if not found."""
        row = self.conn.execute(
            "SELECT * FROM accounts WHERE code = ?", (code,)
        ).fetchone()
        if row is None:
            raise KeyError(f"Account '{code}' not found")
        return _account_from_row(row)

    def get_account_by_id(self, account_id: int) -> Account:
        """Fetch by primary key. Raises KeyError if not found."""
        row = self.conn.execute(
            "SELECT * FROM accounts WHERE id = ?", (account_id,)
        ).fetchone()
        if row is None:
            raise KeyError(f"Account id={account_id} not found")
        return _account_from_row(row)

    def list_accounts(self) -> list[Account]:
        """Return all accounts ordered by code."""
        rows = self.conn.execute(
            "SELECT * FROM accounts ORDER BY code"
        ).fetchall()
        return [_account_from_row(r) for r in rows]

    # ------------------------------------------------------------------
    # Journal entries
    # ------------------------------------------------------------------

    def post_entry(self, entry: JournalEntry) -> JournalEntry:
        """
        Validate and atomically insert a journal entry.

        Validation:
          1. entry.lines must have >= 2 lines
          2. SUM(debit_cents) == SUM(credit_cents)  (balanced)
          3. Every account_id referenced must exist
          4. entry_date must be a valid ISO date string

        Returns the entry with id and posted_at populated.
        """
        # 1. Minimum lines
        if len(entry.lines) < 2:
            raise LedgerError("A journal entry must have at least 2 lines")

        # 2. Date validation
        try:
            date.fromisoformat(entry.entry_date)
        except (ValueError, TypeError):
            raise LedgerError(f"Invalid entry_date: '{entry.entry_date}' (use YYYY-MM-DD)")

        # 3. Balance check
        total_debit = sum(ln.debit_cents for ln in entry.lines)
        total_credit = sum(ln.credit_cents for ln in entry.lines)
        if total_debit != total_credit:
            raise LedgerError(
                f"Entry is not balanced: debits={total_debit} cents, "
                f"credits={total_credit} cents"
            )
        if total_debit == 0:
            raise LedgerError("Entry has zero total value")

        # 4. Account existence check (batch)
        account_ids = {ln.account_id for ln in entry.lines}
        placeholders = ",".join("?" * len(account_ids))
        found = {
            r["id"]
            for r in self.conn.execute(
                f"SELECT id FROM accounts WHERE id IN ({placeholders})",
                list(account_ids),
            ).fetchall()
        }
        missing = account_ids - found
        if missing:
            raise LedgerError(f"Unknown account id(s): {sorted(missing)}")

        # Atomic insert
        try:
            self.conn.execute("BEGIN")
            cur = self.conn.execute(
                "INSERT INTO journal_entries (entry_date, description, reference) "
                "VALUES (?, ?, ?)",
                (entry.entry_date, entry.description, entry.reference),
            )
            entry_id = cur.lastrowid
            self.conn.executemany(
                "INSERT INTO journal_lines "
                "(journal_entry_id, account_id, debit, credit, memo) "
                "VALUES (?, ?, ?, ?, ?)",
                [
                    (entry_id, ln.account_id, ln.debit_cents, ln.credit_cents, ln.memo)
                    for ln in entry.lines
                ],
            )

            # -- Hash chain: chain this entry to the previous one --
            prev_row = self.conn.execute(
                "SELECT chain_hash FROM journal_entries "
                "WHERE id < ? ORDER BY id DESC LIMIT 1",
                (entry_id,),
            ).fetchone()
            prev_hash = prev_row["chain_hash"] if prev_row else GENESIS_HASH

            lines_data = [
                {
                    "id": r["id"],
                    "account_id": r["account_id"],
                    "debit": r["debit"],
                    "credit": r["credit"],
                    "memo": r["memo"],
                }
                for r in self.conn.execute(
                    "SELECT id, account_id, debit, credit, memo "
                    "FROM journal_lines WHERE journal_entry_id = ? ORDER BY id",
                    (entry_id,),
                ).fetchall()
            ]
            posted_at = self.conn.execute(
                "SELECT posted_at FROM journal_entries WHERE id = ?", (entry_id,)
            ).fetchone()["posted_at"]
            chain_hash = compute_entry_hash(
                entry_id=entry_id,
                entry_date=entry.entry_date,
                description=entry.description,
                reference=entry.reference,
                posted_at=posted_at,
                lines=lines_data,
                prev_hash=prev_hash,
            )
            self.conn.execute(
                "UPDATE journal_entries SET chain_hash = ? WHERE id = ?",
                (chain_hash, entry_id),
            )
            # -- end hash chain --

            self.conn.execute("COMMIT")
        except Exception:
            self.conn.execute("ROLLBACK")
            raise

        return self.get_entry(entry_id)

    def get_entry(self, entry_id: int) -> JournalEntry:
        """Fetch a full entry (header + lines) by id. Raises KeyError if not found."""
        row = self.conn.execute(
            "SELECT * FROM journal_entries WHERE id = ?", (entry_id,)
        ).fetchone()
        if row is None:
            raise KeyError(f"Journal entry id={entry_id} not found")
        line_rows = self.conn.execute(
            "SELECT * FROM journal_lines WHERE journal_entry_id = ? ORDER BY id",
            (entry_id,),
        ).fetchall()
        return _entry_from_rows(row, line_rows)

    def list_entries(
        self,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> list[JournalEntry]:
        """
        Return all entry headers (no lines) in date order.
        Optional inclusive ISO date range filter.
        """
        sql = "SELECT * FROM journal_entries WHERE 1=1"
        params: list = []
        if start_date:
            sql += " AND entry_date >= ?"
            params.append(start_date)
        if end_date:
            sql += " AND entry_date <= ?"
            params.append(end_date)
        sql += " ORDER BY entry_date, id"
        rows = self.conn.execute(sql, params).fetchall()
        return [_entry_from_rows(r, []) for r in rows]

    def reverse_entry(
        self,
        entry_id: int,
        reversal_date: str,
        description: str | None = None,
    ) -> JournalEntry:
        """
        Post a new entry that is the mirror image of entry_id
        (debits become credits and vice versa).
        """
        original = self.get_entry(entry_id)
        if description is None:
            description = f"Reversal of entry #{entry_id}"
        reversal_lines = [
            JournalLine(
                account_id=ln.account_id,
                debit_cents=ln.credit_cents,
                credit_cents=ln.debit_cents,
                memo=ln.memo,
            )
            for ln in original.lines
        ]
        reversal = JournalEntry(
            entry_date=reversal_date,
            description=description,
            lines=reversal_lines,
            reference=f"REV-{entry_id}",
        )
        return self.post_entry(reversal)

    # ------------------------------------------------------------------
    # Account balances
    # ------------------------------------------------------------------

    def get_account_balance(
        self,
        account_id: int,
        as_of_date: str | None = None,
    ) -> int:
        """
        Return the NET balance in cents for a single account, following normal
        balance convention:
          - asset / expense:            NET = SUM(debit) - SUM(credit)
          - liability / equity / revenue: NET = SUM(credit) - SUM(debit)
        Positive means a balance in the normal direction. as_of_date is inclusive.
        """
        account = self.get_account_by_id(account_id)
        sql = """
            SELECT COALESCE(SUM(jl.debit), 0)  AS total_debit,
                   COALESCE(SUM(jl.credit), 0) AS total_credit
            FROM   journal_lines jl
            JOIN   journal_entries je ON je.id = jl.journal_entry_id
            WHERE  jl.account_id = ?
        """
        params: list = [account_id]
        if as_of_date:
            sql += " AND je.entry_date <= ?"
            params.append(as_of_date)
        row = self.conn.execute(sql, params).fetchone()
        dr, cr = row["total_debit"], row["total_credit"]
        if account.type in DEBIT_NORMAL:
            return dr - cr
        return cr - dr

    def get_all_balances(
        self,
        as_of_date: str | None = None,
    ) -> dict[int, int]:
        """
        Return {account_id: net_balance_cents} for every account that has activity,
        sign-adjusted per normal balance rules.  Single GROUP BY query.
        """
        sql = """
            SELECT jl.account_id,
                   a.type,
                   COALESCE(SUM(jl.debit), 0)  AS total_debit,
                   COALESCE(SUM(jl.credit), 0) AS total_credit
            FROM   journal_lines jl
            JOIN   journal_entries je ON je.id = jl.journal_entry_id
            JOIN   accounts a ON a.id = jl.account_id
            WHERE  1=1
        """
        params: list = []
        if as_of_date:
            sql += " AND je.entry_date <= ?"
            params.append(as_of_date)
        sql += " GROUP BY jl.account_id, a.type"
        rows = self.conn.execute(sql, params).fetchall()
        result: dict[int, int] = {}
        for r in rows:
            dr, cr = r["total_debit"], r["total_credit"]
            if r["type"] in DEBIT_NORMAL:
                result[r["account_id"]] = dr - cr
            else:
                result[r["account_id"]] = cr - dr
        return result


# ------------------------------------------------------------------
# Private helpers
# ------------------------------------------------------------------

def _account_from_row(row: sqlite3.Row) -> Account:
    return Account(
        id=row["id"],
        code=row["code"],
        name=row["name"],
        type=row["type"],
        description=row["description"],
        created_at=row["created_at"],
    )


def _entry_from_rows(
    header: sqlite3.Row,
    line_rows: list[sqlite3.Row],
) -> JournalEntry:
    lines = [
        JournalLine(
            id=r["id"],
            account_id=r["account_id"],
            debit_cents=r["debit"],
            credit_cents=r["credit"],
            memo=r["memo"],
        )
        for r in line_rows
    ]
    return JournalEntry(
        id=header["id"],
        entry_date=header["entry_date"],
        description=header["description"],
        reference=header["reference"],
        posted_at=header["posted_at"],
        chain_hash=header["chain_hash"] if "chain_hash" in header.keys() else "",
        lines=lines,
    )
