"""Financial report generation: trial balance, balance sheet, income statement."""

from dataclasses import dataclass, field

from .ledger import Ledger
from .models import Account


@dataclass
class TrialBalanceRow:
    code: str
    name: str
    type: str
    debit_cents: int   # raw DR activity (always >= 0)
    credit_cents: int  # raw CR activity (always >= 0)
    net_cents: int     # sign-adjusted per normal balance convention


@dataclass
class TrialBalanceReport:
    as_of_date: str
    rows: list[TrialBalanceRow]
    total_debits: int
    total_credits: int
    is_balanced: bool


@dataclass
class BalanceSheetReport:
    as_of_date: str
    assets: list[tuple[str, str, int]]       # (code, name, net_cents)
    liabilities: list[tuple[str, str, int]]
    equity: list[tuple[str, str, int]]       # includes synthetic net income row
    total_assets: int
    total_liabilities: int
    total_equity: int
    is_balanced: bool


@dataclass
class IncomeStatementReport:
    start_date: str
    end_date: str
    revenues: list[tuple[str, str, int]]    # (code, name, net_cents)
    expenses: list[tuple[str, str, int]]
    total_revenue: int
    total_expenses: int
    net_income: int   # total_revenue - total_expenses (may be negative)


# ------------------------------------------------------------------
# Public report functions
# ------------------------------------------------------------------

def trial_balance(
    ledger: Ledger,
    as_of_date: str | None = None,
) -> TrialBalanceReport:
    """
    Aggregate raw DR/CR totals per account, compute sign-adjusted net,
    and verify the ledger is balanced (total DR == total CR).
    """
    accounts = ledger.list_accounts()
    account_map: dict[int, Account] = {a.id: a for a in accounts}  # type: ignore[index]

    # Raw DR/CR totals per account (not sign-adjusted)
    sql = """
        SELECT jl.account_id,
               COALESCE(SUM(jl.debit), 0)  AS total_debit,
               COALESCE(SUM(jl.credit), 0) AS total_credit
        FROM   journal_lines jl
        JOIN   journal_entries je ON je.id = jl.journal_entry_id
        WHERE  1=1
    """
    params: list = []
    if as_of_date:
        sql += " AND je.entry_date <= ?"
        params.append(as_of_date)
    sql += " GROUP BY jl.account_id"
    raw = {
        r["account_id"]: (r["total_debit"], r["total_credit"])
        for r in ledger.conn.execute(sql, params).fetchall()
    }

    rows: list[TrialBalanceRow] = []
    total_debits = 0
    total_credits = 0

    for account in accounts:
        dr, cr = raw.get(account.id, (0, 0))  # type: ignore[arg-type]
        total_debits += dr
        total_credits += cr
        from .models import DEBIT_NORMAL
        net = (dr - cr) if account.type in DEBIT_NORMAL else (cr - dr)
        rows.append(TrialBalanceRow(
            code=account.code,
            name=account.name,
            type=account.type,
            debit_cents=dr,
            credit_cents=cr,
            net_cents=net,
        ))

    return TrialBalanceReport(
        as_of_date=as_of_date or "all time",
        rows=rows,
        total_debits=total_debits,
        total_credits=total_credits,
        is_balanced=(total_debits == total_credits),
    )


def income_statement(
    ledger: Ledger,
    start_date: str,
    end_date: str,
) -> IncomeStatementReport:
    """Revenue and expense accounts for the given inclusive date range."""
    balances = _period_balances(ledger, start_date, end_date)
    accounts = ledger.list_accounts()

    revenues: list[tuple[str, str, int]] = []
    expenses: list[tuple[str, str, int]] = []

    for acc in accounts:
        net = balances.get(acc.id, 0)  # type: ignore[arg-type]
        if acc.type == "revenue":
            revenues.append((acc.code, acc.name, net))
        elif acc.type == "expense":
            expenses.append((acc.code, acc.name, net))

    total_revenue = sum(r[2] for r in revenues)
    total_expenses = sum(e[2] for e in expenses)

    return IncomeStatementReport(
        start_date=start_date,
        end_date=end_date,
        revenues=revenues,
        expenses=expenses,
        total_revenue=total_revenue,
        total_expenses=total_expenses,
        net_income=total_revenue - total_expenses,
    )


def balance_sheet(
    ledger: Ledger,
    as_of_date: str | None = None,
) -> BalanceSheetReport:
    """
    Assets = Liabilities + Equity.

    A synthetic "Net Income (current period)" line is added to equity so that the
    balance sheet checks out without requiring formal closing entries.  This net
    income figure covers all activity up to as_of_date.
    """
    balances = ledger.get_all_balances(as_of_date)
    accounts = ledger.list_accounts()

    assets: list[tuple[str, str, int]] = []
    liabilities: list[tuple[str, str, int]] = []
    equity_rows: list[tuple[str, str, int]] = []
    revenue_net = 0
    expense_net = 0

    for acc in accounts:
        net = balances.get(acc.id, 0)  # type: ignore[arg-type]
        if acc.type == "asset":
            assets.append((acc.code, acc.name, net))
        elif acc.type == "liability":
            liabilities.append((acc.code, acc.name, net))
        elif acc.type == "equity":
            equity_rows.append((acc.code, acc.name, net))
        elif acc.type == "revenue":
            revenue_net += net
        elif acc.type == "expense":
            expense_net += net

    period_net_income = revenue_net - expense_net
    if period_net_income != 0:
        equity_rows.append(("", "Net Income (current period)", period_net_income))

    total_assets = sum(r[2] for r in assets)
    total_liabilities = sum(r[2] for r in liabilities)
    total_equity = sum(r[2] for r in equity_rows)

    return BalanceSheetReport(
        as_of_date=as_of_date or "all time",
        assets=assets,
        liabilities=liabilities,
        equity=equity_rows,
        total_assets=total_assets,
        total_liabilities=total_liabilities,
        total_equity=total_equity,
        is_balanced=(total_assets == total_liabilities + total_equity),
    )


# ------------------------------------------------------------------
# Private helpers
# ------------------------------------------------------------------

def _period_balances(
    ledger: Ledger,
    start_date: str,
    end_date: str,
) -> dict[int, int]:
    """
    Return sign-adjusted net balances restricted to a date range.
    Used by income_statement (and internally by balance_sheet for net income).
    """
    from .models import DEBIT_NORMAL
    sql = """
        SELECT jl.account_id,
               a.type,
               COALESCE(SUM(jl.debit), 0)  AS total_debit,
               COALESCE(SUM(jl.credit), 0) AS total_credit
        FROM   journal_lines jl
        JOIN   journal_entries je ON je.id = jl.journal_entry_id
        JOIN   accounts a ON a.id = jl.account_id
        WHERE  je.entry_date >= ? AND je.entry_date <= ?
        GROUP BY jl.account_id, a.type
    """
    rows = ledger.conn.execute(sql, [start_date, end_date]).fetchall()
    result: dict[int, int] = {}
    for r in rows:
        dr, cr = r["total_debit"], r["total_credit"]
        if r["type"] in DEBIT_NORMAL:
            result[r["account_id"]] = dr - cr
        else:
            result[r["account_id"]] = cr - dr
    return result
