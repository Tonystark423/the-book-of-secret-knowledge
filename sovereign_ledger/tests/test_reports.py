"""Tests for sovereign_ledger.reports."""

import unittest

from sovereign_ledger import db as _db
from sovereign_ledger.ledger import Ledger
from sovereign_ledger.models import JournalEntry, JournalLine
from sovereign_ledger import reports as _reports


class ReportTestCase(unittest.TestCase):
    """Base class with helpers for posting common transactions."""

    def setUp(self):
        self.conn = _db.get_connection(":memory:")
        _db.initialize_schema(self.conn)
        _db.seed_chart_of_accounts(self.conn)
        self.ledger = Ledger(self.conn)
        self._ids = {}

    def tearDown(self):
        self.conn.close()

    def _id(self, code: str) -> int:
        if code not in self._ids:
            self._ids[code] = self.ledger.get_account(code).id
        return self._ids[code]

    def _post(self, date, description, debit_pairs, credit_pairs):
        """Helper: post an entry from (code, cents) pairs."""
        lines = []
        for code, cents in debit_pairs:
            lines.append(JournalLine(account_id=self._id(code), debit_cents=cents, credit_cents=0))
        for code, cents in credit_pairs:
            lines.append(JournalLine(account_id=self._id(code), debit_cents=0, credit_cents=cents))
        return self.ledger.post_entry(JournalEntry(entry_date=date, description=description, lines=lines))

    def _setup_standard_entries(self):
        """Post a self-consistent set of entries for report testing."""
        # Initial capitalization: Cash DR 10000, Common Stock CR 10000
        self._post("2026-01-01", "Initial capitalization",
                   [("1010", 1000000)], [("3100", 1000000)])
        # Revenue: Cash DR 3500, Revenue CR 3500
        self._post("2026-02-01", "Revenue received",
                   [("1010", 350000)], [("4000", 350000)])
        # Expenses: Operating Expenses DR 2200, Cash CR 2200
        self._post("2026-02-15", "Operating expenses paid",
                   [("5000", 220000)], [("1010", 220000)])


class TestTrialBalance(ReportTestCase):
    def test_trial_balance_balanced(self):
        self._setup_standard_entries()
        report = _reports.trial_balance(self.ledger)
        self.assertTrue(report.is_balanced)

    def test_trial_balance_totals(self):
        self._setup_standard_entries()
        report = _reports.trial_balance(self.ledger)
        self.assertEqual(report.total_debits, report.total_credits)
        # Total DR: 1000000 (cap) + 350000 (revenue) + 220000 (expenses) = 1570000
        self.assertEqual(report.total_debits, 1570000)

    def test_trial_balance_as_of_date(self):
        self._setup_standard_entries()
        report_jan = _reports.trial_balance(self.ledger, as_of_date="2026-01-31")
        # Only capitalization entry: DR=CR=1000000
        self.assertEqual(report_jan.total_debits, 1000000)
        self.assertEqual(report_jan.total_credits, 1000000)

    def test_trial_balance_empty_ledger(self):
        report = _reports.trial_balance(self.ledger)
        self.assertTrue(report.is_balanced)
        self.assertEqual(report.total_debits, 0)


class TestIncomeStatement(ReportTestCase):
    def test_net_income(self):
        self._setup_standard_entries()
        report = _reports.income_statement(self.ledger, "2026-01-01", "2026-12-31")
        self.assertEqual(report.total_revenue, 350000)
        self.assertEqual(report.total_expenses, 220000)
        self.assertEqual(report.net_income, 130000)

    def test_income_statement_date_filter(self):
        self._setup_standard_entries()
        # Only January — no revenue/expense entries in Jan
        report = _reports.income_statement(self.ledger, "2026-01-01", "2026-01-31")
        self.assertEqual(report.total_revenue, 0)
        self.assertEqual(report.total_expenses, 0)
        self.assertEqual(report.net_income, 0)

    def test_net_loss(self):
        self._post("2026-03-01", "Big expense",
                   [("5000", 500000)], [("1010", 500000)])
        report = _reports.income_statement(self.ledger, "2026-01-01", "2026-12-31")
        self.assertLess(report.net_income, 0)


class TestBalanceSheet(ReportTestCase):
    def test_balance_sheet_balanced(self):
        self._setup_standard_entries()
        report = _reports.balance_sheet(self.ledger)
        self.assertTrue(report.is_balanced)

    def test_balance_sheet_totals(self):
        self._setup_standard_entries()
        report = _reports.balance_sheet(self.ledger)
        # Cash: 1000000 + 350000 - 220000 = 1130000
        self.assertEqual(report.total_assets, 1130000)
        self.assertEqual(report.total_liabilities, 0)
        # Equity: 1000000 (stock) + 130000 (net income) = 1130000
        self.assertEqual(report.total_equity, 1130000)
        self.assertEqual(report.total_assets, report.total_liabilities + report.total_equity)

    def test_balance_sheet_synthetic_net_income(self):
        self._setup_standard_entries()
        report = _reports.balance_sheet(self.ledger)
        equity_names = [row[1] for row in report.equity]
        self.assertIn("Net Income (current period)", equity_names)
        net_income_row = next(r for r in report.equity if r[1] == "Net Income (current period)")
        self.assertEqual(net_income_row[2], 130000)

    def test_balance_sheet_as_of_date(self):
        self._setup_standard_entries()
        report_jan = _reports.balance_sheet(self.ledger, as_of_date="2026-01-31")
        # Only capitalization; Cash=1000000, Stock=1000000, no net income
        self.assertEqual(report_jan.total_assets, 1000000)
        self.assertEqual(report_jan.total_equity, 1000000)
        self.assertTrue(report_jan.is_balanced)

    def test_balance_sheet_with_liability(self):
        # DR Cash 5000, CR AP 5000
        self._post("2026-01-15", "Payable",
                   [("1010", 500000)], [("2010", 500000)])
        report = _reports.balance_sheet(self.ledger)
        self.assertEqual(report.total_liabilities, 500000)
        self.assertTrue(report.is_balanced)


if __name__ == "__main__":
    unittest.main()
