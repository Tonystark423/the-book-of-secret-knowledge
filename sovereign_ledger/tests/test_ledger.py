"""Tests for sovereign_ledger.ledger."""

import unittest

from sovereign_ledger import db as _db
from sovereign_ledger.ledger import Ledger, LedgerError
from sovereign_ledger.models import JournalEntry, JournalLine


class LedgerTestCase(unittest.TestCase):
    """Base class: in-memory DB with schema and default accounts seeded."""

    def setUp(self):
        self.conn = _db.get_connection(":memory:")
        _db.initialize_schema(self.conn)
        _db.seed_chart_of_accounts(self.conn)
        self.ledger = Ledger(self.conn)

    def tearDown(self):
        self.conn.close()

    def _cash_id(self):
        return self.ledger.get_account("1010").id

    def _stock_id(self):
        return self.ledger.get_account("3100").id

    def _revenue_id(self):
        return self.ledger.get_account("4000").id

    def _expense_id(self):
        return self.ledger.get_account("5000").id

    def _ap_id(self):
        return self.ledger.get_account("2010").id

    def _simple_entry(self, date="2026-01-01", dr_cents=100000, cr_cents=100000):
        """Post a simple Cash DR / Common Stock CR entry."""
        return self.ledger.post_entry(JournalEntry(
            entry_date=date,
            description="Test entry",
            lines=[
                JournalLine(account_id=self._cash_id(), debit_cents=dr_cents, credit_cents=0),
                JournalLine(account_id=self._stock_id(), debit_cents=0, credit_cents=cr_cents),
            ],
        ))


class TestCreateAccount(LedgerTestCase):
    def test_create_account_success(self):
        acc = self.ledger.create_account("9001", "Test Asset", "asset", "A test account")
        self.assertIsNotNone(acc.id)
        self.assertEqual(acc.code, "9001")
        self.assertEqual(acc.name, "Test Asset")
        self.assertEqual(acc.type, "asset")

    def test_create_account_duplicate_code_raises(self):
        self.ledger.create_account("9002", "First", "asset")
        with self.assertRaises(LedgerError):
            self.ledger.create_account("9002", "Second", "liability")

    def test_create_account_invalid_type_raises(self):
        with self.assertRaises(LedgerError):
            self.ledger.create_account("9003", "Bad", "bogus")

    def test_get_account_not_found_raises(self):
        with self.assertRaises(KeyError):
            self.ledger.get_account("9999")

    def test_list_accounts_ordered_by_code(self):
        accounts = self.ledger.list_accounts()
        codes = [a.code for a in accounts]
        self.assertEqual(codes, sorted(codes))


class TestPostEntry(LedgerTestCase):
    def test_post_entry_success(self):
        entry = self._simple_entry()
        self.assertIsNotNone(entry.id)
        self.assertEqual(entry.entry_date, "2026-01-01")
        self.assertEqual(len(entry.lines), 2)

    def test_post_entry_unbalanced_raises(self):
        with self.assertRaises(LedgerError):
            self.ledger.post_entry(JournalEntry(
                entry_date="2026-01-01",
                description="Unbalanced",
                lines=[
                    JournalLine(account_id=self._cash_id(), debit_cents=100, credit_cents=0),
                    JournalLine(account_id=self._stock_id(), debit_cents=0, credit_cents=50),
                ],
            ))

    def test_post_entry_single_line_raises(self):
        with self.assertRaises(LedgerError):
            self.ledger.post_entry(JournalEntry(
                entry_date="2026-01-01",
                description="One line",
                lines=[
                    JournalLine(account_id=self._cash_id(), debit_cents=100, credit_cents=0),
                ],
            ))

    def test_post_entry_zero_value_raises(self):
        with self.assertRaises(LedgerError):
            self.ledger.post_entry(JournalEntry(
                entry_date="2026-01-01",
                description="Zero",
                lines=[
                    JournalLine(account_id=self._cash_id(), debit_cents=0, credit_cents=0),
                    JournalLine(account_id=self._stock_id(), debit_cents=0, credit_cents=0),
                ],
            ))

    def test_post_entry_unknown_account_raises(self):
        with self.assertRaises(LedgerError):
            self.ledger.post_entry(JournalEntry(
                entry_date="2026-01-01",
                description="Bad account",
                lines=[
                    JournalLine(account_id=99999, debit_cents=100, credit_cents=0),
                    JournalLine(account_id=self._stock_id(), debit_cents=0, credit_cents=100),
                ],
            ))

    def test_post_entry_invalid_date_raises(self):
        with self.assertRaises(LedgerError):
            self.ledger.post_entry(JournalEntry(
                entry_date="not-a-date",
                description="Bad date",
                lines=[
                    JournalLine(account_id=self._cash_id(), debit_cents=100, credit_cents=0),
                    JournalLine(account_id=self._stock_id(), debit_cents=0, credit_cents=100),
                ],
            ))

    def test_get_entry_roundtrip(self):
        posted = self._simple_entry(dr_cents=500000, cr_cents=500000)
        fetched = self.ledger.get_entry(posted.id)
        self.assertEqual(fetched.id, posted.id)
        self.assertEqual(fetched.description, "Test entry")
        self.assertEqual(len(fetched.lines), 2)
        self.assertEqual(fetched.lines[0].debit_cents, 500000)
        self.assertEqual(fetched.lines[1].credit_cents, 500000)

    def test_get_entry_not_found_raises(self):
        with self.assertRaises(KeyError):
            self.ledger.get_entry(99999)


class TestListEntries(LedgerTestCase):
    def test_list_entries_date_filter(self):
        self._simple_entry(date="2026-01-01")
        self._simple_entry(date="2026-02-15")
        self._simple_entry(date="2026-03-31")

        all_entries = self.ledger.list_entries()
        self.assertEqual(len(all_entries), 3)

        jan_only = self.ledger.list_entries(start_date="2026-01-01", end_date="2026-01-31")
        self.assertEqual(len(jan_only), 1)
        self.assertEqual(jan_only[0].entry_date, "2026-01-01")

        q1 = self.ledger.list_entries(start_date="2026-01-01", end_date="2026-03-31")
        self.assertEqual(len(q1), 3)

        after_feb = self.ledger.list_entries(start_date="2026-03-01")
        self.assertEqual(len(after_feb), 1)


class TestReverseEntry(LedgerTestCase):
    def test_reverse_entry(self):
        original = self._simple_entry(dr_cents=200000, cr_cents=200000)
        reversal = self.ledger.reverse_entry(original.id, reversal_date="2026-02-01")

        self.assertNotEqual(reversal.id, original.id)
        self.assertEqual(reversal.entry_date, "2026-02-01")
        # Original: Cash DR 200000, Stock CR 200000
        # Reversal: Cash CR 200000, Stock DR 200000
        cash_line = next(l for l in reversal.lines if l.account_id == self._cash_id())
        stock_line = next(l for l in reversal.lines if l.account_id == self._stock_id())
        self.assertEqual(cash_line.credit_cents, 200000)
        self.assertEqual(cash_line.debit_cents, 0)
        self.assertEqual(stock_line.debit_cents, 200000)
        self.assertEqual(stock_line.credit_cents, 0)


class TestAccountBalance(LedgerTestCase):
    def test_asset_balance(self):
        # DR Cash 10000, CR Stock 10000
        self._simple_entry(dr_cents=1000000, cr_cents=1000000)
        cash_id = self._cash_id()
        balance = self.ledger.get_account_balance(cash_id)
        self.assertEqual(balance, 1000000)  # asset DR normal: DR - CR

    def test_liability_balance(self):
        # DR Cash, CR AP (liability)
        ap_id = self._ap_id()
        cash_id = self._cash_id()
        self.ledger.post_entry(JournalEntry(
            entry_date="2026-01-01",
            description="AP entry",
            lines=[
                JournalLine(account_id=cash_id, debit_cents=50000, credit_cents=0),
                JournalLine(account_id=ap_id, debit_cents=0, credit_cents=50000),
            ],
        ))
        balance = self.ledger.get_account_balance(ap_id)
        self.assertEqual(balance, 50000)  # liability CR normal: CR - DR

    def test_balance_as_of_date(self):
        self._simple_entry(date="2026-01-01", dr_cents=100000, cr_cents=100000)
        self._simple_entry(date="2026-06-01", dr_cents=50000, cr_cents=50000)
        cash_id = self._cash_id()

        balance_jan = self.ledger.get_account_balance(cash_id, as_of_date="2026-01-31")
        self.assertEqual(balance_jan, 100000)

        balance_all = self.ledger.get_account_balance(cash_id)
        self.assertEqual(balance_all, 150000)

    def test_get_all_balances(self):
        self._simple_entry(dr_cents=1000000, cr_cents=1000000)
        balances = self.ledger.get_all_balances()
        cash_id = self._cash_id()
        stock_id = self._stock_id()
        self.assertEqual(balances[cash_id], 1000000)
        self.assertEqual(balances[stock_id], 1000000)

    def test_balanced_ledger_invariant(self):
        """Net of all sign-adjusted balances equals zero (assets=liabilities+equity)."""
        self._simple_entry(dr_cents=1000000, cr_cents=1000000)
        self.ledger.post_entry(JournalEntry(
            entry_date="2026-01-02",
            description="Revenue",
            lines=[
                JournalLine(account_id=self._cash_id(), debit_cents=50000, credit_cents=0),
                JournalLine(account_id=self._revenue_id(), debit_cents=0, credit_cents=50000),
            ],
        ))
        # Retrieve raw DR/CR for each account; global sum(DR) == sum(CR)
        rows = self.conn.execute(
            "SELECT COALESCE(SUM(debit),0) AS dr, COALESCE(SUM(credit),0) AS cr "
            "FROM journal_lines"
        ).fetchone()
        self.assertEqual(rows["dr"], rows["cr"])


if __name__ == "__main__":
    unittest.main()
