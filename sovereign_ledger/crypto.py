"""Cryptocurrency asset tracking with FIFO cost-basis accounting.

Operations
----------
buy            Purchase crypto with cash.  Fees are capitalised into cost basis.
sell           Dispose of crypto for cash; realise gain/loss via FIFO.
transfer_in    Receive crypto from an external wallet at a stated cost basis.
transfer_out   Send crypto to an external wallet (non-taxable; removes lots at cost).
stake_reward   Receive staking / yield income at fair market value.

All monetary amounts are integer USD cents.  Crypto quantities are stored as
Python Decimal strings so no floating-point precision is lost.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

from .ledger import Ledger, LedgerError
from .models import JournalEntry, JournalLine


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass
class CryptoAsset:
    id: int
    code: str
    name: str
    decimals: int
    account_id: int


@dataclass
class CryptoHolding:
    code: str
    name: str
    quantity: Decimal
    cost_basis_cents: int   # proportional FIFO cost of remaining lots


@dataclass
class RealizedGainRow:
    tx_date: str
    asset_code: str
    quantity: Decimal
    proceeds_cents: int
    cost_basis_cents: int
    realized_gain_cents: int   # negative = loss


# ---------------------------------------------------------------------------
# CryptoLedger
# ---------------------------------------------------------------------------

class CryptoLedger:
    """
    High-level interface for cryptocurrency operations.  Wraps a Ledger so that
    every crypto event is recorded as a balanced double-entry journal entry and
    its cost-basis data is stored in the crypto_lots / crypto_transactions tables.
    """

    def __init__(self, ledger: Ledger) -> None:
        self.ledger = ledger
        self.conn = ledger.conn

    # ------------------------------------------------------------------
    # Asset registry
    # ------------------------------------------------------------------

    def add_asset(
        self,
        code: str,
        name: str,
        decimals: int = 8,
        account_code: str = "1300",
    ) -> CryptoAsset:
        """
        Register a new cryptocurrency.

        If *account_code* does not already exist in the chart of accounts, a
        new asset account with that code is created automatically.
        """
        try:
            account = self.ledger.get_account(account_code)
        except KeyError:
            account = self.ledger.create_account(
                code=account_code,
                name=f"{name} Holdings",
                type_="asset",
                description=f"Holdings of {code.upper()}",
            )

        code = code.upper()
        existing = self.conn.execute(
            "SELECT id FROM crypto_assets WHERE code = ?", (code,)
        ).fetchone()
        if existing:
            raise LedgerError(f"Crypto asset '{code}' is already registered")

        cur = self.conn.execute(
            "INSERT INTO crypto_assets (code, name, decimals, account_id) "
            "VALUES (?, ?, ?, ?)",
            (code, name, decimals, account.id),
        )
        self.conn.commit()
        return self._asset_by_id(cur.lastrowid)

    def get_asset(self, code: str) -> CryptoAsset:
        row = self.conn.execute(
            "SELECT * FROM crypto_assets WHERE code = ?", (code.upper(),)
        ).fetchone()
        if row is None:
            raise KeyError(
                f"Crypto asset '{code}' not found. "
                "Register it first with 'crypto add-asset'."
            )
        return CryptoAsset(
            id=row["id"], code=row["code"], name=row["name"],
            decimals=row["decimals"], account_id=row["account_id"],
        )

    def list_assets(self) -> list[CryptoAsset]:
        rows = self.conn.execute(
            "SELECT * FROM crypto_assets ORDER BY code"
        ).fetchall()
        return [
            CryptoAsset(
                id=r["id"], code=r["code"], name=r["name"],
                decimals=r["decimals"], account_id=r["account_id"],
            )
            for r in rows
        ]

    # ------------------------------------------------------------------
    # Core operations
    # ------------------------------------------------------------------

    def buy(
        self,
        asset_code: str,
        quantity: Decimal | str | float,
        price_usd: str | float,
        date: str,
        fee_usd: str | float = "0",
        cash_account_code: str = "1010",
        notes: str = "",
    ) -> int:
        """
        Record a crypto purchase.

        Fees are capitalised into the cost basis (the lot's total_cost_cents
        includes the fee, so the effective per-unit cost is elevated).

        Journal
        -------
        DR  Digital Assets      qty × price + fee
        CR  Cash                qty × price + fee
        """
        asset = self.get_asset(asset_code)
        qty = _to_decimal(quantity)
        price_cents = _usd_to_cents(price_usd)
        fee_cents = _usd_to_cents(fee_usd)
        total_cost_cents = _qty_times_cents(qty, price_cents) + fee_cents

        if total_cost_cents <= 0:
            raise LedgerError("Purchase total must be positive")

        cash_acct = self.ledger.get_account(cash_account_code)

        entry = self.ledger.post_entry(JournalEntry(
            entry_date=date,
            description=(
                f"Buy {_fmt_qty(qty, asset.decimals)} {asset.code}"
                f" @ ${_cents_to_usd(price_cents)}"
                + (f" (fee ${_cents_to_usd(fee_cents)})" if fee_cents else "")
            ),
            reference="CRYPTO-BUY",
            lines=[
                JournalLine(account_id=asset.account_id, debit_cents=total_cost_cents, credit_cents=0),
                JournalLine(account_id=cash_acct.id,     debit_cents=0, credit_cents=total_cost_cents),
            ],
        ))

        self.conn.execute(
            "INSERT INTO crypto_lots "
            "(asset_id, acquired_date, quantity, total_cost_cents, remaining, source, journal_entry_id)"
            " VALUES (?, ?, ?, ?, ?, 'buy', ?)",
            (asset.id, date, str(qty), total_cost_cents, str(qty), entry.id),
        )
        self.conn.execute(
            "INSERT INTO crypto_transactions "
            "(type, asset_id, quantity, unit_price_cents, fee_cents, cost_basis_cents,"
            " tx_date, journal_entry_id, notes)"
            " VALUES ('buy', ?, ?, ?, ?, ?, ?, ?, ?)",
            (asset.id, str(qty), price_cents, fee_cents, total_cost_cents, date, entry.id, notes),
        )
        self.conn.commit()
        return entry.id

    def sell(
        self,
        asset_code: str,
        quantity: Decimal | str | float,
        price_usd: str | float,
        date: str,
        fee_usd: str | float = "0",
        cash_account_code: str = "1010",
        notes: str = "",
    ) -> int:
        """
        Record a crypto sale using FIFO cost-basis.

        Net proceeds = (qty × price) − fee.
        Realized gain/loss = net proceeds − FIFO cost basis.

        Journal (gain)
        --------------
        DR  Cash                net_proceeds
        CR  Digital Assets      cost_basis
        CR  Realized Gains      gain

        Journal (loss)
        --------------
        DR  Cash                net_proceeds
        DR  Realized Losses     loss
        CR  Digital Assets      cost_basis

        Journal (breakeven, gain == 0)
        --------------------------------
        DR  Cash                net_proceeds
        CR  Digital Assets      cost_basis
        """
        asset = self.get_asset(asset_code)
        qty = _to_decimal(quantity)
        price_cents = _usd_to_cents(price_usd)
        fee_cents = _usd_to_cents(fee_usd)
        gross_proceeds = _qty_times_cents(qty, price_cents)
        net_proceeds = gross_proceeds - fee_cents

        if net_proceeds < 0:
            raise LedgerError("Net proceeds cannot be negative (fee exceeds gross proceeds)")

        # Plan FIFO lot consumption (READ-ONLY — no DB writes yet so post_entry
        # can open its own BEGIN/COMMIT without hitting a nested-transaction error).
        cost_basis, lot_updates = _plan_fifo_consumption(self.conn, asset.id, qty)
        gain = net_proceeds - cost_basis

        cash_acct = self.ledger.get_account(cash_account_code)

        if gain > 0:
            gains_acct = self.ledger.get_account("4200")
            lines = [
                JournalLine(account_id=cash_acct.id,       debit_cents=net_proceeds, credit_cents=0),
                JournalLine(account_id=asset.account_id,   debit_cents=0, credit_cents=cost_basis),
                JournalLine(account_id=gains_acct.id,      debit_cents=0, credit_cents=gain),
            ]
            gain_str = f"gain ${_cents_to_usd(gain)}"
        elif gain < 0:
            losses_acct = self.ledger.get_account("5200")
            loss = -gain
            lines = [
                JournalLine(account_id=cash_acct.id,       debit_cents=net_proceeds, credit_cents=0),
                JournalLine(account_id=losses_acct.id,     debit_cents=loss,        credit_cents=0),
                JournalLine(account_id=asset.account_id,   debit_cents=0,           credit_cents=cost_basis),
            ]
            gain_str = f"loss ${_cents_to_usd(loss)}"
        else:
            lines = [
                JournalLine(account_id=cash_acct.id,       debit_cents=net_proceeds, credit_cents=0),
                JournalLine(account_id=asset.account_id,   debit_cents=0,            credit_cents=cost_basis),
            ]
            gain_str = "breakeven"

        entry = self.ledger.post_entry(JournalEntry(
            entry_date=date,
            description=(
                f"Sell {_fmt_qty(qty, asset.decimals)} {asset.code}"
                f" @ ${_cents_to_usd(price_cents)} [{gain_str}]"
            ),
            reference="CRYPTO-SELL",
            lines=lines,
        ))
        # post_entry committed its own transaction; now apply lot updates.
        _apply_lot_updates(self.conn, lot_updates)
        self.conn.execute(
            "INSERT INTO crypto_transactions "
            "(type, asset_id, quantity, unit_price_cents, fee_cents, proceeds_cents,"
            " cost_basis_cents, realized_gain_cents, tx_date, journal_entry_id, notes)"
            " VALUES ('sell', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (asset.id, str(qty), price_cents, fee_cents, net_proceeds,
             cost_basis, gain, date, entry.id, notes),
        )
        self.conn.commit()
        return entry.id

    def transfer_in(
        self,
        asset_code: str,
        quantity: Decimal | str | float,
        cost_basis_usd: str | float,
        date: str,
        notes: str = "",
    ) -> int:
        """
        Record crypto received from an external wallet.

        The caller must supply the historical USD cost basis (the original
        acquisition cost, not the current fair value).  This cost basis is
        preserved in a new FIFO lot and used for future gain/loss calculations.

        Journal
        -------
        DR  Digital Assets        cost_basis
        CR  Crypto Contributions  cost_basis
        """
        asset = self.get_asset(asset_code)
        qty = _to_decimal(quantity)
        total_cost_cents = _usd_to_cents(cost_basis_usd)

        if total_cost_cents <= 0:
            raise LedgerError("Cost basis for a transfer in must be positive")

        contrib_acct = self.ledger.get_account("3200")

        entry = self.ledger.post_entry(JournalEntry(
            entry_date=date,
            description=(
                f"Transfer in {_fmt_qty(qty, asset.decimals)} {asset.code}"
                f" (cost basis ${_cents_to_usd(total_cost_cents)})"
            ),
            reference="CRYPTO-XFER-IN",
            lines=[
                JournalLine(account_id=asset.account_id,  debit_cents=total_cost_cents, credit_cents=0),
                JournalLine(account_id=contrib_acct.id,   debit_cents=0, credit_cents=total_cost_cents),
            ],
        ))

        self.conn.execute(
            "INSERT INTO crypto_lots "
            "(asset_id, acquired_date, quantity, total_cost_cents, remaining, source, journal_entry_id)"
            " VALUES (?, ?, ?, ?, ?, 'transfer_in', ?)",
            (asset.id, date, str(qty), total_cost_cents, str(qty), entry.id),
        )
        self.conn.execute(
            "INSERT INTO crypto_transactions "
            "(type, asset_id, quantity, cost_basis_cents, tx_date, journal_entry_id, notes)"
            " VALUES ('transfer_in', ?, ?, ?, ?, ?, ?)",
            (asset.id, str(qty), total_cost_cents, date, entry.id, notes),
        )
        self.conn.commit()
        return entry.id

    def transfer_out(
        self,
        asset_code: str,
        quantity: Decimal | str | float,
        date: str,
        notes: str = "",
    ) -> int:
        """
        Record crypto sent to an external wallet (non-taxable movement).

        Lots are consumed FIFO at their recorded cost basis; no gain/loss is
        recognised because the asset is not being disposed of for cash.

        Journal
        -------
        DR  Crypto Contributions  cost_basis
        CR  Digital Assets        cost_basis
        """
        asset = self.get_asset(asset_code)
        qty = _to_decimal(quantity)
        # Plan only (read-only) so post_entry can open its own transaction.
        cost_basis, lot_updates = _plan_fifo_consumption(self.conn, asset.id, qty)

        if cost_basis == 0:
            raise LedgerError(
                "All consumed lots have zero cost basis; cannot post a zero-value entry."
            )

        contrib_acct = self.ledger.get_account("3200")

        entry = self.ledger.post_entry(JournalEntry(
            entry_date=date,
            description=(
                f"Transfer out {_fmt_qty(qty, asset.decimals)} {asset.code}"
                f" (cost basis ${_cents_to_usd(cost_basis)})"
            ),
            reference="CRYPTO-XFER-OUT",
            lines=[
                JournalLine(account_id=contrib_acct.id,  debit_cents=cost_basis, credit_cents=0),
                JournalLine(account_id=asset.account_id, debit_cents=0,          credit_cents=cost_basis),
            ],
        ))

        # post_entry committed; now write lot updates.
        _apply_lot_updates(self.conn, lot_updates)
        self.conn.execute(
            "INSERT INTO crypto_transactions "
            "(type, asset_id, quantity, cost_basis_cents, tx_date, journal_entry_id, notes)"
            " VALUES ('transfer_out', ?, ?, ?, ?, ?, ?)",
            (asset.id, str(qty), cost_basis, date, entry.id, notes),
        )
        self.conn.commit()
        return entry.id

    def stake_reward(
        self,
        asset_code: str,
        quantity: Decimal | str | float,
        fair_value_usd: str | float,
        date: str,
        notes: str = "",
    ) -> int:
        """
        Record a staking or yield reward received.

        Income is recognised at the total fair market value of the tokens
        received.  The same amount becomes the cost basis for a new FIFO lot
        (i.e., FMV at receipt is your cost for future gain/loss purposes).

        Journal
        -------
        DR  Digital Assets   total_fmv
        CR  Staking Income   total_fmv
        """
        asset = self.get_asset(asset_code)
        qty = _to_decimal(quantity)
        total_fmv_cents = _usd_to_cents(fair_value_usd)

        if total_fmv_cents <= 0:
            raise LedgerError("Fair market value for a staking reward must be positive")

        staking_acct = self.ledger.get_account("4100")

        entry = self.ledger.post_entry(JournalEntry(
            entry_date=date,
            description=(
                f"Staking reward {_fmt_qty(qty, asset.decimals)} {asset.code}"
                f" @ FMV ${_cents_to_usd(total_fmv_cents)}"
            ),
            reference="CRYPTO-STAKE",
            lines=[
                JournalLine(account_id=asset.account_id,  debit_cents=total_fmv_cents, credit_cents=0),
                JournalLine(account_id=staking_acct.id,   debit_cents=0, credit_cents=total_fmv_cents),
            ],
        ))

        self.conn.execute(
            "INSERT INTO crypto_lots "
            "(asset_id, acquired_date, quantity, total_cost_cents, remaining, source, journal_entry_id)"
            " VALUES (?, ?, ?, ?, ?, 'stake_reward', ?)",
            (asset.id, date, str(qty), total_fmv_cents, str(qty), entry.id),
        )
        self.conn.execute(
            "INSERT INTO crypto_transactions "
            "(type, asset_id, quantity, cost_basis_cents, tx_date, journal_entry_id, notes)"
            " VALUES ('stake_reward', ?, ?, ?, ?, ?, ?)",
            (asset.id, str(qty), total_fmv_cents, date, entry.id, notes),
        )
        self.conn.commit()
        return entry.id

    # ------------------------------------------------------------------
    # Reports
    # ------------------------------------------------------------------

    def holdings_report(self) -> list[CryptoHolding]:
        """
        Current holdings per asset with proportional FIFO cost basis.
        Only includes assets that have been registered (even if balance is zero).
        """
        result = []
        for asset in self.list_assets():
            rows = self.conn.execute(
                "SELECT quantity, total_cost_cents, remaining "
                "FROM crypto_lots WHERE asset_id = ? ORDER BY acquired_date, id",
                (asset.id,),
            ).fetchall()
            total_qty = Decimal("0")
            total_cost = 0
            for row in rows:
                rem = Decimal(row["remaining"])
                if rem > 0:
                    orig_qty = Decimal(row["quantity"])
                    # Proportional cost: remaining / original × lot_total_cost
                    proportional = int(
                        (Decimal(row["total_cost_cents"]) * rem / orig_qty).quantize(
                            Decimal("1"), rounding=ROUND_HALF_UP
                        )
                    )
                    total_qty += rem
                    total_cost += proportional
            result.append(CryptoHolding(
                code=asset.code,
                name=asset.name,
                quantity=total_qty,
                cost_basis_cents=total_cost,
            ))
        return result

    def realized_gains_report(
        self,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> list[RealizedGainRow]:
        """
        All realised gain/loss events from sell transactions,
        optionally filtered by an inclusive date range.
        """
        sql = (
            "SELECT ct.tx_date, ca.code, ct.quantity, "
            "ct.proceeds_cents, ct.cost_basis_cents, ct.realized_gain_cents "
            "FROM crypto_transactions ct "
            "JOIN crypto_assets ca ON ca.id = ct.asset_id "
            "WHERE ct.type = 'sell'"
        )
        params: list = []
        if start_date:
            sql += " AND ct.tx_date >= ?"
            params.append(start_date)
        if end_date:
            sql += " AND ct.tx_date <= ?"
            params.append(end_date)
        sql += " ORDER BY ct.tx_date, ct.id"
        rows = self.conn.execute(sql, params).fetchall()
        return [
            RealizedGainRow(
                tx_date=r["tx_date"],
                asset_code=r["code"],
                quantity=Decimal(r["quantity"]),
                proceeds_cents=r["proceeds_cents"],
                cost_basis_cents=r["cost_basis_cents"],
                realized_gain_cents=r["realized_gain_cents"],
            )
            for r in rows
        ]

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _asset_by_id(self, asset_id: int) -> CryptoAsset:
        row = self.conn.execute(
            "SELECT * FROM crypto_assets WHERE id = ?", (asset_id,)
        ).fetchone()
        return CryptoAsset(
            id=row["id"], code=row["code"], name=row["name"],
            decimals=row["decimals"], account_id=row["account_id"],
        )


# ---------------------------------------------------------------------------
# FIFO lot consumption — two-phase to avoid nested-transaction conflicts
# ---------------------------------------------------------------------------

def _plan_fifo_consumption(
    conn: sqlite3.Connection,
    asset_id: int,
    qty_to_sell: Decimal,
) -> tuple[int, list[tuple[int, str]]]:
    """
    READ-ONLY phase: compute the FIFO cost basis and the lot updates needed,
    without writing anything to the database.

    Returns
    -------
    (total_cost_cents, [(lot_id, new_remaining_str), ...])

    Raises LedgerError if available quantity is insufficient.
    """
    lots = conn.execute(
        "SELECT id, quantity, total_cost_cents, remaining "
        "FROM crypto_lots WHERE asset_id = ? ORDER BY acquired_date, id",
        (asset_id,),
    ).fetchall()

    lots = [lot for lot in lots if Decimal(lot["remaining"]) > 0]
    total_available = sum(Decimal(lot["remaining"]) for lot in lots)

    if total_available < qty_to_sell:
        raise LedgerError(
            f"Insufficient holdings: available {total_available}, requested {qty_to_sell}"
        )

    total_cost = 0
    remaining_to_sell = qty_to_sell
    updates: list[tuple[int, str]] = []

    for lot in lots:
        if remaining_to_sell <= 0:
            break
        lot_remaining = Decimal(lot["remaining"])
        lot_orig_qty = Decimal(lot["quantity"])
        lot_cost = lot["total_cost_cents"]

        consumed = min(lot_remaining, remaining_to_sell)
        consumed_cost = int(
            (Decimal(lot_cost) * consumed / lot_orig_qty).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP
            )
        )
        total_cost += consumed_cost
        updates.append((lot["id"], str(lot_remaining - consumed)))
        remaining_to_sell -= consumed

    return total_cost, updates


def _apply_lot_updates(
    conn: sqlite3.Connection,
    updates: list[tuple[int, str]],
) -> None:
    """WRITE phase: apply the lot.remaining updates planned by _plan_fifo_consumption."""
    for lot_id, new_remaining in updates:
        conn.execute(
            "UPDATE crypto_lots SET remaining = ? WHERE id = ?",
            (new_remaining, lot_id),
        )


# Keep a convenience wrapper for callers that don't need the two-phase split.
def _consume_lots_fifo(
    conn: sqlite3.Connection,
    asset_id: int,
    qty_to_sell: Decimal,
) -> int:
    """Plan + apply in one call (only safe when NOT inside post_entry's transaction)."""
    cost, updates = _plan_fifo_consumption(conn, asset_id, qty_to_sell)
    _apply_lot_updates(conn, updates)
    return cost


# ---------------------------------------------------------------------------
# Monetary / quantity helpers
# ---------------------------------------------------------------------------

def _to_decimal(value: Decimal | str | float | int) -> Decimal:
    d = Decimal(str(value))
    if d <= 0:
        raise LedgerError("Quantity must be positive")
    return d


def _usd_to_cents(amount) -> int:
    """Convert a USD amount (str/float/Decimal/int) to integer cents."""
    d = Decimal(str(amount))
    if d < 0:
        raise LedgerError("USD amount cannot be negative")
    return int(d.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) * 100)


def _qty_times_cents(qty: Decimal, cents_per_unit: int) -> int:
    """Multiply a crypto quantity by a per-unit price (cents), round to cent."""
    return int(
        (qty * Decimal(cents_per_unit)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    )


def _fmt_qty(qty: Decimal, decimals: int = 8) -> str:
    return str(qty.quantize(Decimal("0." + "0" * decimals)))


def _cents_to_usd(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    c = abs(cents)
    return f"{sign}{c // 100:,}.{c % 100:02d}"
