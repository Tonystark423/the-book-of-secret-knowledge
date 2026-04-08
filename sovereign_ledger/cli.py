"""
Command-line interface for the Sovereign Ledger.

Usage:
    sovereign-ledger [--db PATH] <command> [options]

Global option:
    --db PATH   Path to the SQLite database file.
                Defaults to the LEDGER_DB environment variable, or 'ledger.db'.

Commands:
    init
    account add --code CODE --name NAME --type TYPE [--desc TEXT]
    account list
    entry post --date DATE --desc TEXT [--ref REF] --debit CODE AMT ... --credit CODE AMT ...
    entry list [--from DATE] [--to DATE]
    entry show ID
    entry reverse ID --date DATE [--desc TEXT]
    report trial-balance [--as-of DATE]
    report balance-sheet [--as-of DATE]
    report income-statement --from DATE --to DATE
"""

import argparse
import os
import sys

from . import db as _db
from .ledger import Ledger, LedgerError
from .models import JournalEntry, JournalLine, decimal_to_cents, cents_to_decimal
from . import reports as _reports
from .crypto import CryptoLedger, _cents_to_usd
from .integrity import verify_chain


# ------------------------------------------------------------------
# Formatting helpers
# ------------------------------------------------------------------

def format_amount(cents: int) -> str:
    """Format integer cents as a human-readable dollar amount (e.g. 10,000.00)."""
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    dollars = cents // 100
    frac = cents % 100
    return f"{sign}{dollars:,}.{frac:02d}"


def _col(text: str, width: int, align: str = "<") -> str:
    """Left- or right-align text in a fixed-width column."""
    return f"{text:{align}{width}}"


def _hr(width: int) -> str:
    return "-" * width


def _print_table(headers: list[tuple[str, int, str]], rows: list[list[str]]) -> None:
    """
    Print a simple fixed-width table.
    headers: [(label, width, align), ...]
    rows: list of lists of cell strings
    """
    header_line = "  ".join(_col(h, w, a) for h, w, a in headers)
    sep_line = "  ".join("-" * w for _, w, _ in headers)
    print(header_line)
    print(sep_line)
    for row in rows:
        print("  ".join(_col(cell, w, a) for cell, (_, w, a) in zip(row, headers)))


# ------------------------------------------------------------------
# Sub-command handlers
# ------------------------------------------------------------------

def cmd_init(args: argparse.Namespace, conn) -> int:
    _db.initialize_schema(conn)
    _db.seed_chart_of_accounts(conn)
    _db.ensure_crypto_accounts(conn)
    print(f"Ledger initialized: {args.db}")
    return 0


def cmd_account_add(args: argparse.Namespace, conn) -> int:
    ledger = Ledger(conn)
    try:
        account = ledger.create_account(
            code=args.code,
            name=args.name,
            type_=args.type,
            description=args.desc or "",
        )
    except LedgerError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    print(f"Account created: {account.code}  {account.name}  [{account.type}]")
    return 0


def cmd_account_list(args: argparse.Namespace, conn) -> int:
    ledger = Ledger(conn)
    accounts = ledger.list_accounts()
    if not accounts:
        print("No accounts found. Run 'init' to seed default accounts.")
        return 0
    headers = [("CODE", 6, "<"), ("NAME", 30, "<"), ("TYPE", 10, "<"), ("DESCRIPTION", 40, "<")]
    rows = [
        [a.code, a.name, a.type, a.description]
        for a in accounts
    ]
    _print_table(headers, rows)
    return 0


def cmd_entry_post(args: argparse.Namespace, conn) -> int:
    ledger = Ledger(conn)

    # Parse --debit CODE AMT pairs
    lines: list[JournalLine] = []
    for code, amt_str in args.debit or []:
        try:
            cents = decimal_to_cents(amt_str)
        except ValueError as e:
            print(f"ERROR: --debit {code}: {e}", file=sys.stderr)
            return 1
        try:
            account = ledger.get_account(code)
        except KeyError:
            print(f"ERROR: Account '{code}' not found", file=sys.stderr)
            return 1
        lines.append(JournalLine(account_id=account.id, debit_cents=cents, credit_cents=0))

    for code, amt_str in args.credit or []:
        try:
            cents = decimal_to_cents(amt_str)
        except ValueError as e:
            print(f"ERROR: --credit {code}: {e}", file=sys.stderr)
            return 1
        try:
            account = ledger.get_account(code)
        except KeyError:
            print(f"ERROR: Account '{code}' not found", file=sys.stderr)
            return 1
        lines.append(JournalLine(account_id=account.id, debit_cents=0, credit_cents=cents))

    entry = JournalEntry(
        entry_date=args.date,
        description=args.desc,
        reference=args.ref or "",
        lines=lines,
    )
    try:
        posted = ledger.post_entry(entry)
    except LedgerError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    print(f"Entry #{posted.id} posted on {posted.entry_date}")
    return 0


def cmd_entry_list(args: argparse.Namespace, conn) -> int:
    ledger = Ledger(conn)
    start = getattr(args, "from_date", None)
    end = getattr(args, "to_date", None)
    entries = ledger.list_entries(start_date=start, end_date=end)
    if not entries:
        print("No entries found.")
        return 0
    headers = [("ID", 6, ">"), ("DATE", 12, "<"), ("REF", 14, "<"), ("DESCRIPTION", 50, "<")]
    rows = [
        [str(e.id), e.entry_date, e.reference or "", e.description]
        for e in entries
    ]
    _print_table(headers, rows)
    return 0


def cmd_entry_show(args: argparse.Namespace, conn) -> int:
    ledger = Ledger(conn)
    try:
        entry = ledger.get_entry(args.id)
    except KeyError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1

    ref_str = f"  Ref: {entry.reference}" if entry.reference else ""
    print(f"Entry #{entry.id}  {entry.entry_date}  \"{entry.description}\"{ref_str}")
    print(f"Posted: {entry.posted_at}")
    if entry.chain_hash:
        print(f"Hash:   {entry.chain_hash}")
    print(_hr(72))
    print(f"  {'DR/CR':<5}  {'CODE':<6}  {'ACCOUNT':<30}  {'DEBIT':>12}  {'CREDIT':>12}")
    print(f"  {_hr(5)}  {_hr(6)}  {_hr(30)}  {_hr(12)}  {_hr(12)}")
    total_dr = 0
    total_cr = 0
    for ln in entry.lines:
        try:
            account = ledger.get_account_by_id(ln.account_id)
            code = account.code
            name = account.name
        except KeyError:
            code, name = str(ln.account_id), "(unknown)"
        side = "DR" if ln.debit_cents else "CR"
        dr_str = format_amount(ln.debit_cents) if ln.debit_cents else ""
        cr_str = format_amount(ln.credit_cents) if ln.credit_cents else ""
        print(f"  {side:<5}  {code:<6}  {name:<30}  {dr_str:>12}  {cr_str:>12}")
        total_dr += ln.debit_cents
        total_cr += ln.credit_cents
    print(f"  {_hr(5)}  {_hr(6)}  {_hr(30)}  {_hr(12)}  {_hr(12)}")
    print(f"  {'TOTAL':<5}  {'':6}  {'':30}  {format_amount(total_dr):>12}  {format_amount(total_cr):>12}")
    return 0


def cmd_entry_reverse(args: argparse.Namespace, conn) -> int:
    ledger = Ledger(conn)
    try:
        reversal = ledger.reverse_entry(
            entry_id=args.id,
            reversal_date=args.date,
            description=args.desc,
        )
    except (KeyError, LedgerError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    print(f"Reversal entry #{reversal.id} posted on {reversal.entry_date}")
    return 0


def cmd_report_trial_balance(args: argparse.Namespace, conn) -> int:
    ledger = Ledger(conn)
    report = _reports.trial_balance(ledger, as_of_date=args.as_of)

    print(f"\nTRIAL BALANCE — As of {report.as_of_date}")
    print("=" * 68)
    print(f"  {'CODE':<6}  {'ACCOUNT':<30}  {'DEBIT':>12}  {'CREDIT':>12}")
    print(f"  {_hr(6)}  {_hr(30)}  {_hr(12)}  {_hr(12)}")
    for row in report.rows:
        dr_str = format_amount(row.debit_cents) if row.debit_cents else ""
        cr_str = format_amount(row.credit_cents) if row.credit_cents else ""
        print(f"  {row.code:<6}  {row.name:<30}  {dr_str:>12}  {cr_str:>12}")
    print(f"  {_hr(6)}  {_hr(30)}  {_hr(12)}  {_hr(12)}")
    print(
        f"  {'TOTAL':<6}  {'':30}  "
        f"{format_amount(report.total_debits):>12}  "
        f"{format_amount(report.total_credits):>12}"
    )
    if report.is_balanced:
        print("\nLEDGER IS BALANCED")
    else:
        print(f"\nWARNING: LEDGER IS NOT BALANCED", file=sys.stderr)
    return 0


def cmd_report_balance_sheet(args: argparse.Namespace, conn) -> int:
    ledger = Ledger(conn)
    report = _reports.balance_sheet(ledger, as_of_date=args.as_of)

    W = 50
    print(f"\nBALANCE SHEET — As of {report.as_of_date}")
    print("=" * W)

    def _section(title: str, rows: list[tuple[str, str, int]], total: int) -> None:
        print(f"\n{title}")
        for code, name, cents in rows:
            label = f"  {code}  {name}" if code else f"  {name}"
            print(f"  {label:<40}  {format_amount(cents):>10}")
        print(f"  {'':40}  {_hr(10)}")
        prefix = "TOTAL " + title
        print(f"  {prefix:<40}  {format_amount(total):>10}")

    _section("ASSETS", report.assets, report.total_assets)
    _section("LIABILITIES", report.liabilities, report.total_liabilities)
    _section("EQUITY", report.equity, report.total_equity)

    print(f"\n  {'TOTAL LIABILITIES + EQUITY':<40}  {format_amount(report.total_liabilities + report.total_equity):>10}")
    if report.is_balanced:
        print("\nBALANCE SHEET CHECKS OUT")
    else:
        print("\nWARNING: BALANCE SHEET DOES NOT BALANCE", file=sys.stderr)
    return 0


def cmd_report_income_statement(args: argparse.Namespace, conn) -> int:
    ledger = Ledger(conn)
    report = _reports.income_statement(ledger, start_date=args.from_date, end_date=args.to_date)

    W = 50
    print(f"\nINCOME STATEMENT — {report.start_date} to {report.end_date}")
    print("=" * W)

    def _section(title: str, rows: list[tuple[str, str, int]], total: int) -> None:
        print(f"\n{title}")
        for code, name, cents in rows:
            print(f"  {code}  {name:<35}  {format_amount(cents):>10}")
        print(f"  {'':40}  {_hr(10)}")
        prefix = "TOTAL " + title
        print(f"  {prefix:<40}  {format_amount(total):>10}")

    _section("REVENUE", report.revenues, report.total_revenue)
    _section("EXPENSES", report.expenses, report.total_expenses)

    print(f"\n  {'':40}  {_hr(10)}")
    label = "NET INCOME" if report.net_income >= 0 else "NET LOSS"
    print(f"  {label:<40}  {format_amount(report.net_income):>10}")
    return 0


# ------------------------------------------------------------------
# Crypto sub-command handlers
# ------------------------------------------------------------------

def cmd_crypto_add_asset(args: argparse.Namespace, conn) -> int:
    _db.ensure_crypto_accounts(conn)
    ledger = Ledger(conn)
    crypto = CryptoLedger(ledger)
    try:
        asset = crypto.add_asset(
            code=args.code,
            name=args.name,
            decimals=args.decimals,
            account_code=args.account,
        )
    except (LedgerError, KeyError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    print(f"Asset registered: {asset.code}  {asset.name}  (decimals={asset.decimals})")
    return 0


def cmd_crypto_list_assets(args: argparse.Namespace, conn) -> int:
    ledger = Ledger(conn)
    crypto = CryptoLedger(ledger)
    assets = crypto.list_assets()
    if not assets:
        print("No crypto assets registered. Use 'crypto add-asset' to register one.")
        return 0
    headers = [("CODE", 8, "<"), ("NAME", 24, "<"), ("DECIMALS", 9, ">"), ("ACCOUNT_ID", 12, ">")]
    rows = [[a.code, a.name, str(a.decimals), str(a.account_id)] for a in assets]
    _print_table(headers, rows)
    return 0


def _crypto_op(args: argparse.Namespace, conn, op: str) -> int:
    """Shared runner for buy / sell / transfer-in / transfer-out / stake-reward."""
    _db.ensure_crypto_accounts(conn)
    ledger = Ledger(conn)
    crypto = CryptoLedger(ledger)
    try:
        if op == "buy":
            eid = crypto.buy(
                asset_code=args.asset, quantity=args.qty,
                price_usd=args.price, date=args.date,
                fee_usd=getattr(args, "fee", "0") or "0",
                cash_account_code=getattr(args, "cash", "1010") or "1010",
            )
            print(f"Buy recorded — entry #{eid}")
        elif op == "sell":
            eid = crypto.sell(
                asset_code=args.asset, quantity=args.qty,
                price_usd=args.price, date=args.date,
                fee_usd=getattr(args, "fee", "0") or "0",
                cash_account_code=getattr(args, "cash", "1010") or "1010",
            )
            print(f"Sell recorded — entry #{eid}")
        elif op == "transfer-in":
            eid = crypto.transfer_in(
                asset_code=args.asset, quantity=args.qty,
                cost_basis_usd=args.cost, date=args.date,
            )
            print(f"Transfer in recorded — entry #{eid}")
        elif op == "transfer-out":
            eid = crypto.transfer_out(
                asset_code=args.asset, quantity=args.qty, date=args.date,
            )
            print(f"Transfer out recorded — entry #{eid}")
        elif op == "stake-reward":
            eid = crypto.stake_reward(
                asset_code=args.asset, quantity=args.qty,
                fair_value_usd=args.fmv, date=args.date,
            )
            print(f"Staking reward recorded — entry #{eid}")
    except (LedgerError, KeyError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    return 0


def cmd_crypto_holdings(args: argparse.Namespace, conn) -> int:
    ledger = Ledger(conn)
    crypto = CryptoLedger(ledger)
    holdings = crypto.holdings_report()
    if not holdings:
        print("No crypto assets registered.")
        return 0
    print(f"\nCRYPTO HOLDINGS")
    print("=" * 58)
    headers = [("ASSET", 6, "<"), ("NAME", 20, "<"), ("QUANTITY", 20, ">"), ("COST BASIS", 14, ">")]
    rows = [
        [h.code, h.name, str(h.quantity), f"${_cents_to_usd(h.cost_basis_cents)}"]
        for h in holdings
    ]
    _print_table(headers, rows)
    total_cost = sum(h.cost_basis_cents for h in holdings)
    print(f"\n  {'TOTAL COST BASIS':<46}  ${_cents_to_usd(total_cost):>12}")
    return 0


def cmd_crypto_gains(args: argparse.Namespace, conn) -> int:
    ledger = Ledger(conn)
    crypto = CryptoLedger(ledger)
    start = getattr(args, "from_date", None)
    end = getattr(args, "to_date", None)
    rows = crypto.realized_gains_report(start_date=start, end_date=end)
    if not rows:
        print("No realized gain/loss events found.")
        return 0
    period = ""
    if start or end:
        period = f" ({start or '...'} → {end or '...'})"
    print(f"\nREALIZED GAINS / LOSSES{period}")
    print("=" * 76)
    headers = [
        ("DATE", 12, "<"), ("ASSET", 6, "<"), ("QTY", 16, ">"),
        ("PROCEEDS", 12, ">"), ("COST BASIS", 12, ">"), ("GAIN/LOSS", 12, ">"),
    ]
    table_rows = [
        [
            r.tx_date,
            r.asset_code,
            str(r.quantity),
            f"${_cents_to_usd(r.proceeds_cents)}",
            f"${_cents_to_usd(r.cost_basis_cents)}",
            f"${_cents_to_usd(r.realized_gain_cents)}",
        ]
        for r in rows
    ]
    _print_table(headers, table_rows)
    total_gain = sum(r.realized_gain_cents for r in rows)
    label = "NET REALIZED GAIN" if total_gain >= 0 else "NET REALIZED LOSS"
    print(f"\n  {label:<62}  ${_cents_to_usd(total_gain):>12}")
    return 0


# ------------------------------------------------------------------
# Integrity sub-command handlers
# ------------------------------------------------------------------

def cmd_integrity_verify(args: argparse.Namespace, conn) -> int:
    result = verify_chain(conn)
    if result.ok:
        print(f"INTEGRITY OK  —  {result.message}")
        return 0
    else:
        print(f"INTEGRITY FAILED  —  {result.message}", file=sys.stderr)
        return 1


# ------------------------------------------------------------------
# Parser construction
# ------------------------------------------------------------------

def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sovereign-ledger",
        description="Sovereign Ledger — Stark Financial Holdings",
    )
    parser.add_argument(
        "--db",
        default=os.environ.get("LEDGER_DB", "ledger.db"),
        metavar="PATH",
        help="SQLite database file (default: $LEDGER_DB or ledger.db)",
    )
    sub = parser.add_subparsers(dest="command", metavar="command")
    sub.required = True

    # init
    sub.add_parser("init", help="Initialize ledger and seed default accounts")

    # account
    acc_parser = sub.add_parser("account", help="Manage chart of accounts")
    acc_sub = acc_parser.add_subparsers(dest="account_cmd", metavar="action")
    acc_sub.required = True

    add_p = acc_sub.add_parser("add", help="Add a new account")
    add_p.add_argument("--code", required=True, help="Account code (e.g. 1010)")
    add_p.add_argument("--name", required=True, help="Account name")
    add_p.add_argument(
        "--type", required=True,
        choices=["asset", "liability", "equity", "revenue", "expense"],
        help="Account type",
    )
    add_p.add_argument("--desc", default="", help="Optional description")

    acc_sub.add_parser("list", help="List chart of accounts")

    # entry
    entry_parser = sub.add_parser("entry", help="Manage journal entries")
    entry_sub = entry_parser.add_subparsers(dest="entry_cmd", metavar="action")
    entry_sub.required = True

    post_p = entry_sub.add_parser("post", help="Post a journal entry")
    post_p.add_argument("--date", required=True, help="Entry date (YYYY-MM-DD)")
    post_p.add_argument("--desc", required=True, help="Entry description")
    post_p.add_argument("--ref", default="", help="Optional reference (invoice #, etc.)")
    post_p.add_argument(
        "--debit", nargs=2, metavar=("CODE", "AMOUNT"), action="append",
        help="Debit line: account code and amount. Repeatable.",
    )
    post_p.add_argument(
        "--credit", nargs=2, metavar=("CODE", "AMOUNT"), action="append",
        help="Credit line: account code and amount. Repeatable.",
    )

    list_p = entry_sub.add_parser("list", help="List journal entries")
    list_p.add_argument("--from", dest="from_date", metavar="DATE", help="Start date (inclusive)")
    list_p.add_argument("--to", dest="to_date", metavar="DATE", help="End date (inclusive)")

    show_p = entry_sub.add_parser("show", help="Show a single journal entry")
    show_p.add_argument("id", type=int, help="Entry ID")

    rev_p = entry_sub.add_parser("reverse", help="Post a reversing entry")
    rev_p.add_argument("id", type=int, help="Entry ID to reverse")
    rev_p.add_argument("--date", required=True, help="Reversal date (YYYY-MM-DD)")
    rev_p.add_argument("--desc", default=None, help="Optional reversal description")

    # crypto
    crypto_parser = sub.add_parser("crypto", help="Cryptocurrency asset tracking")
    crypto_sub = crypto_parser.add_subparsers(dest="crypto_cmd", metavar="action")
    crypto_sub.required = True

    ca_p = crypto_sub.add_parser("add-asset", help="Register a new crypto asset")
    ca_p.add_argument("--code",     required=True, help="Ticker symbol (e.g. BTC)")
    ca_p.add_argument("--name",     required=True, help="Full name (e.g. Bitcoin)")
    ca_p.add_argument("--decimals", type=int, default=8, help="Decimal precision (default 8)")
    ca_p.add_argument("--account",  default="1300", metavar="CODE",
                      help="Asset account code (default: 1300 Digital Assets)")

    crypto_sub.add_parser("list-assets", help="List registered crypto assets")

    buy_p = crypto_sub.add_parser("buy", help="Record a crypto purchase")
    buy_p.add_argument("--asset", required=True, metavar="CODE")
    buy_p.add_argument("--qty",   required=True, metavar="AMOUNT")
    buy_p.add_argument("--price", required=True, metavar="USD", help="Price per unit in USD")
    buy_p.add_argument("--date",  required=True, metavar="YYYY-MM-DD")
    buy_p.add_argument("--fee",   default="0",   metavar="USD", help="Exchange/network fee in USD")
    buy_p.add_argument("--cash",  default="1010", metavar="CODE", help="Cash account code")

    sell_p = crypto_sub.add_parser("sell", help="Record a crypto sale (FIFO gain/loss)")
    sell_p.add_argument("--asset", required=True, metavar="CODE")
    sell_p.add_argument("--qty",   required=True, metavar="AMOUNT")
    sell_p.add_argument("--price", required=True, metavar="USD", help="Sale price per unit in USD")
    sell_p.add_argument("--date",  required=True, metavar="YYYY-MM-DD")
    sell_p.add_argument("--fee",   default="0",   metavar="USD")
    sell_p.add_argument("--cash",  default="1010", metavar="CODE")

    xin_p = crypto_sub.add_parser("transfer-in",
                                   help="Record receipt of crypto from an external wallet")
    xin_p.add_argument("--asset", required=True, metavar="CODE")
    xin_p.add_argument("--qty",   required=True, metavar="AMOUNT")
    xin_p.add_argument("--cost",  required=True, metavar="USD",
                        help="Total historical cost basis in USD")
    xin_p.add_argument("--date",  required=True, metavar="YYYY-MM-DD")

    xout_p = crypto_sub.add_parser("transfer-out",
                                    help="Record sending crypto to an external wallet")
    xout_p.add_argument("--asset", required=True, metavar="CODE")
    xout_p.add_argument("--qty",   required=True, metavar="AMOUNT")
    xout_p.add_argument("--date",  required=True, metavar="YYYY-MM-DD")

    sr_p = crypto_sub.add_parser("stake-reward", help="Record a staking or yield reward")
    sr_p.add_argument("--asset", required=True, metavar="CODE")
    sr_p.add_argument("--qty",   required=True, metavar="AMOUNT")
    sr_p.add_argument("--fmv",   required=True, metavar="USD",
                       help="Total fair market value of tokens received, in USD")
    sr_p.add_argument("--date",  required=True, metavar="YYYY-MM-DD")

    holdings_p = crypto_sub.add_parser("holdings", help="Current holdings and cost basis")

    gains_p = crypto_sub.add_parser("gains", help="Realized gain/loss report")
    gains_p.add_argument("--from", dest="from_date", metavar="DATE", default=None)
    gains_p.add_argument("--to",   dest="to_date",   metavar="DATE", default=None)

    # integrity
    int_parser = sub.add_parser("integrity", help="Tamper-evident ledger verification")
    int_sub = int_parser.add_subparsers(dest="integrity_cmd", metavar="action")
    int_sub.required = True
    int_sub.add_parser("verify", help="Walk the hash-chain and verify every entry")

    # report
    rep_parser = sub.add_parser("report", help="Generate financial reports")
    rep_sub = rep_parser.add_subparsers(dest="report_cmd", metavar="report")
    rep_sub.required = True

    tb_p = rep_sub.add_parser("trial-balance", help="Trial balance")
    tb_p.add_argument("--as-of", dest="as_of", default=None, metavar="DATE", help="As-of date")

    bs_p = rep_sub.add_parser("balance-sheet", help="Balance sheet")
    bs_p.add_argument("--as-of", dest="as_of", default=None, metavar="DATE", help="As-of date")

    is_p = rep_sub.add_parser("income-statement", help="Income statement")
    is_p.add_argument("--from", dest="from_date", required=True, metavar="DATE")
    is_p.add_argument("--to", dest="to_date", required=True, metavar="DATE")

    return parser


# ------------------------------------------------------------------
# Entry point
# ------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    try:
        conn = _db.get_connection(args.db)
        _db.initialize_schema(conn)
    except Exception as e:
        print(f"ERROR: Could not open database '{args.db}': {e}", file=sys.stderr)
        return 2

    try:
        if args.command == "init":
            return cmd_init(args, conn)

        elif args.command == "account":
            if args.account_cmd == "add":
                return cmd_account_add(args, conn)
            elif args.account_cmd == "list":
                return cmd_account_list(args, conn)

        elif args.command == "entry":
            if args.entry_cmd == "post":
                return cmd_entry_post(args, conn)
            elif args.entry_cmd == "list":
                return cmd_entry_list(args, conn)
            elif args.entry_cmd == "show":
                return cmd_entry_show(args, conn)
            elif args.entry_cmd == "reverse":
                return cmd_entry_reverse(args, conn)

        elif args.command == "crypto":
            if args.crypto_cmd == "add-asset":
                return cmd_crypto_add_asset(args, conn)
            elif args.crypto_cmd == "list-assets":
                return cmd_crypto_list_assets(args, conn)
            elif args.crypto_cmd in ("buy", "sell", "transfer-in", "transfer-out", "stake-reward"):
                return _crypto_op(args, conn, args.crypto_cmd)
            elif args.crypto_cmd == "holdings":
                return cmd_crypto_holdings(args, conn)
            elif args.crypto_cmd == "gains":
                return cmd_crypto_gains(args, conn)

        elif args.command == "integrity":
            if args.integrity_cmd == "verify":
                return cmd_integrity_verify(args, conn)

        elif args.command == "report":
            if args.report_cmd == "trial-balance":
                return cmd_report_trial_balance(args, conn)
            elif args.report_cmd == "balance-sheet":
                return cmd_report_balance_sheet(args, conn)
            elif args.report_cmd == "income-statement":
                return cmd_report_income_statement(args, conn)

    except Exception as e:
        print(f"ERROR: Unexpected error: {e}", file=sys.stderr)
        return 2
    finally:
        conn.close()

    return 0


if __name__ == "__main__":
    sys.exit(main())
