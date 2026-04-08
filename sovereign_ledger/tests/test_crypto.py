"""Tests for CryptoLedger (sovereign_ledger.crypto)."""

import unittest
from decimal import Decimal

from sovereign_ledger import db as _db
from sovereign_ledger.ledger import Ledger, LedgerError
from sovereign_ledger.crypto import CryptoLedger
from sovereign_ledger.integrity import verify_chain


class CryptoBase(unittest.TestCase):
    def setUp(self):
        self.conn = _db.get_connection(":memory:")
        _db.initialize_schema(self.conn)
        _db.seed_chart_of_accounts(self.conn)
        # seed_chart_of_accounts already includes all crypto accounts
        self.ledger = Ledger(self.conn)
        self.crypto = CryptoLedger(self.ledger)
        self.btc = self.crypto.add_asset("BTC", "Bitcoin", account_code="1300")

    def tearDown(self):
        self.conn.close()


# ---------------------------------------------------------------------------
# Asset registry
# ---------------------------------------------------------------------------

class TestAddAsset(CryptoBase):
    def test_basic_registration(self):
        eth = self.crypto.add_asset("ETH", "Ethereum", account_code="1300")
        self.assertEqual(eth.code, "ETH")
        self.assertEqual(eth.decimals, 8)

    def test_code_normalised_to_upper(self):
        asset = self.crypto.add_asset("sol", "Solana", account_code="1300")
        self.assertEqual(asset.code, "SOL")

    def test_duplicate_code_raises(self):
        with self.assertRaises(LedgerError):
            self.crypto.add_asset("BTC", "Bitcoin 2", account_code="1300")

    def test_list_assets_ordered(self):
        self.crypto.add_asset("ETH", "Ethereum", account_code="1300")
        assets = self.crypto.list_assets()
        codes = [a.code for a in assets]
        self.assertEqual(codes, sorted(codes))

    def test_auto_creates_account_if_missing(self):
        self.crypto.add_asset("DOT", "Polkadot", account_code="1350")
        acct = self.ledger.get_account("1350")
        self.assertEqual(acct.type, "asset")


# ---------------------------------------------------------------------------
# Buy
# ---------------------------------------------------------------------------

class TestBuy(CryptoBase):
    def test_balanced_journal_entry(self):
        eid = self.crypto.buy("BTC", "0.5", "45000", "2026-01-01")
        entry = self.ledger.get_entry(eid)
        total_dr = sum(ln.debit_cents  for ln in entry.lines)
        total_cr = sum(ln.credit_cents for ln in entry.lines)
        self.assertEqual(total_dr, total_cr)

    def test_correct_amount_no_fee(self):
        eid = self.crypto.buy("BTC", "1.0", "45000", "2026-01-01")
        entry = self.ledger.get_entry(eid)
        self.assertEqual(entry.lines[0].debit_cents, 4_500_000)

    def test_fee_capitalised_into_cost(self):
        # 0.5 BTC × $45,000 + $25 fee = $22,525.00
        eid = self.crypto.buy("BTC", "0.5", "45000", "2026-01-01", fee_usd="25")
        entry = self.ledger.get_entry(eid)
        self.assertEqual(entry.lines[0].debit_cents, 2_252_500)

    def test_creates_lot(self):
        self.crypto.buy("BTC", "0.5", "45000", "2026-01-01")
        holdings = self.crypto.holdings_report()
        btc = next(h for h in holdings if h.code == "BTC")
        self.assertEqual(btc.quantity, Decimal("0.5"))
        self.assertEqual(btc.cost_basis_cents, 2_250_000)

    def test_chain_intact_after_buy(self):
        self.crypto.buy("BTC", "0.5", "45000", "2026-01-01")
        self.assertTrue(verify_chain(self.conn).ok)


# ---------------------------------------------------------------------------
# Sell
# ---------------------------------------------------------------------------

class TestSell(CryptoBase):
    def _buy_one(self, qty="1.0", price="40000", date="2026-01-01"):
        self.crypto.buy("BTC", qty, price, date)

    def test_balanced_sell_entry(self):
        self._buy_one()
        eid = self.crypto.sell("BTC", "1.0", "50000", "2026-02-01")
        entry = self.ledger.get_entry(eid)
        total_dr = sum(ln.debit_cents  for ln in entry.lines)
        total_cr = sum(ln.credit_cents for ln in entry.lines)
        self.assertEqual(total_dr, total_cr)

    def test_gain_recognised(self):
        self._buy_one("1.0", "40000")
        self.crypto.sell("BTC", "1.0", "50000", "2026-02-01")
        rows = self.crypto.realized_gains_report()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].realized_gain_cents, 1_000_000)   # $10,000

    def test_loss_recognised(self):
        self._buy_one("1.0", "50000")
        self.crypto.sell("BTC", "1.0", "40000", "2026-02-01")
        rows = self.crypto.realized_gains_report()
        self.assertEqual(rows[0].realized_gain_cents, -1_000_000)  # -$10,000

    def test_breakeven_no_gain_line(self):
        self._buy_one("1.0", "45000")
        eid = self.crypto.sell("BTC", "1.0", "45000", "2026-02-01")
        entry = self.ledger.get_entry(eid)
        self.assertEqual(len(entry.lines), 2)                      # no gain/loss line
        rows = self.crypto.realized_gains_report()
        self.assertEqual(rows[0].realized_gain_cents, 0)

    def test_fee_reduces_net_proceeds(self):
        self._buy_one("1.0", "40000")
        # Sell at $50,000 with $100 fee → net = $49,900; gain = $9,900
        self.crypto.sell("BTC", "1.0", "50000", "2026-02-01", fee_usd="100")
        rows = self.crypto.realized_gains_report()
        self.assertEqual(rows[0].proceeds_cents, 4_990_000)
        self.assertEqual(rows[0].realized_gain_cents, 990_000)

    def test_fifo_order(self):
        # Lot 1: 1 BTC @ $40,000
        self.crypto.buy("BTC", "1.0", "40000", "2026-01-01")
        # Lot 2: 1 BTC @ $50,000
        self.crypto.buy("BTC", "1.0", "50000", "2026-02-01")
        # Sell 1 BTC — should consume lot 1 at $40,000
        self.crypto.sell("BTC", "1.0", "45000", "2026-03-01")
        rows = self.crypto.realized_gains_report()
        self.assertEqual(rows[0].cost_basis_cents, 4_000_000)
        self.assertEqual(rows[0].realized_gain_cents, 500_000)     # $5,000

    def test_fifo_partial_lot(self):
        # Buy 1.0 BTC @ $40,000; sell 0.5 BTC → cost basis = $20,000
        self.crypto.buy("BTC", "1.0", "40000", "2026-01-01")
        self.crypto.sell("BTC", "0.5", "45000", "2026-02-01")
        rows = self.crypto.realized_gains_report()
        self.assertEqual(rows[0].cost_basis_cents, 2_000_000)

    def test_insufficient_holdings_raises(self):
        self.crypto.buy("BTC", "0.5", "45000", "2026-01-01")
        with self.assertRaises(LedgerError):
            self.crypto.sell("BTC", "1.0", "45000", "2026-01-02")

    def test_holdings_zero_after_full_sell(self):
        self._buy_one()
        self.crypto.sell("BTC", "1.0", "48000", "2026-02-01")
        holdings = self.crypto.holdings_report()
        btc = next(h for h in holdings if h.code == "BTC")
        self.assertEqual(btc.quantity, Decimal("0"))
        self.assertEqual(btc.cost_basis_cents, 0)

    def test_gains_report_date_filter(self):
        self._buy_one("2.0", "40000", "2026-01-01")
        self.crypto.sell("BTC", "1.0", "50000", "2026-02-01")
        self.crypto.sell("BTC", "1.0", "55000", "2026-03-01")
        rows = self.crypto.realized_gains_report(start_date="2026-03-01")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].tx_date, "2026-03-01")

    def test_chain_intact_after_sell(self):
        self._buy_one()
        self.crypto.sell("BTC", "1.0", "50000", "2026-02-01")
        self.assertTrue(verify_chain(self.conn).ok)


# ---------------------------------------------------------------------------
# Transfer in
# ---------------------------------------------------------------------------

class TestTransferIn(CryptoBase):
    def test_balanced_entry(self):
        eid = self.crypto.transfer_in("BTC", "0.25", "11250", "2026-01-01")
        entry = self.ledger.get_entry(eid)
        total_dr = sum(ln.debit_cents  for ln in entry.lines)
        total_cr = sum(ln.credit_cents for ln in entry.lines)
        self.assertEqual(total_dr, total_cr)

    def test_lot_created_with_correct_cost(self):
        self.crypto.transfer_in("BTC", "0.5", "22500", "2026-01-01")
        holdings = self.crypto.holdings_report()
        btc = next(h for h in holdings if h.code == "BTC")
        self.assertEqual(btc.quantity, Decimal("0.5"))
        self.assertEqual(btc.cost_basis_cents, 2_250_000)

    def test_transferred_in_lot_used_for_fifo(self):
        # Transfer in 1 BTC at $30,000; sell → cost basis should be $30,000
        self.crypto.transfer_in("BTC", "1.0", "30000", "2026-01-01")
        self.crypto.sell("BTC", "1.0", "45000", "2026-02-01")
        rows = self.crypto.realized_gains_report()
        self.assertEqual(rows[0].cost_basis_cents, 3_000_000)

    def test_zero_cost_raises(self):
        with self.assertRaises(LedgerError):
            self.crypto.transfer_in("BTC", "1.0", "0", "2026-01-01")


# ---------------------------------------------------------------------------
# Transfer out
# ---------------------------------------------------------------------------

class TestTransferOut(CryptoBase):
    def test_balanced_entry(self):
        self.crypto.buy("BTC", "1.0", "40000", "2026-01-01")
        eid = self.crypto.transfer_out("BTC", "0.5", "2026-02-01")
        entry = self.ledger.get_entry(eid)
        total_dr = sum(ln.debit_cents  for ln in entry.lines)
        total_cr = sum(ln.credit_cents for ln in entry.lines)
        self.assertEqual(total_dr, total_cr)

    def test_reduces_holdings(self):
        self.crypto.buy("BTC", "1.0", "40000", "2026-01-01")
        self.crypto.transfer_out("BTC", "0.5", "2026-02-01")
        holdings = self.crypto.holdings_report()
        btc = next(h for h in holdings if h.code == "BTC")
        self.assertEqual(btc.quantity, Decimal("0.5"))

    def test_insufficient_raises(self):
        self.crypto.buy("BTC", "0.5", "40000", "2026-01-01")
        with self.assertRaises(LedgerError):
            self.crypto.transfer_out("BTC", "1.0", "2026-02-01")


# ---------------------------------------------------------------------------
# Stake reward
# ---------------------------------------------------------------------------

class TestStakeReward(CryptoBase):
    def setUp(self):
        super().setUp()
        self.crypto.add_asset("ETH", "Ethereum", account_code="1300")

    def test_balanced_entry(self):
        eid = self.crypto.stake_reward("ETH", "0.05", "150", "2026-01-01")
        entry = self.ledger.get_entry(eid)
        total_dr = sum(ln.debit_cents  for ln in entry.lines)
        total_cr = sum(ln.credit_cents for ln in entry.lines)
        self.assertEqual(total_dr, total_cr)

    def test_amount_and_lot(self):
        self.crypto.stake_reward("ETH", "0.05", "150", "2026-01-01")
        holdings = self.crypto.holdings_report()
        eth = next(h for h in holdings if h.code == "ETH")
        self.assertEqual(eth.quantity, Decimal("0.05"))
        self.assertEqual(eth.cost_basis_cents, 15_000)   # $150

    def test_staking_income_credited(self):
        eid = self.crypto.stake_reward("ETH", "1.0", "3000", "2026-01-01")
        entry = self.ledger.get_entry(eid)
        staking_acct = self.ledger.get_account("4100")
        cr_lines = [ln for ln in entry.lines if ln.account_id == staking_acct.id]
        self.assertEqual(len(cr_lines), 1)
        self.assertEqual(cr_lines[0].credit_cents, 300_000)

    def test_reward_lot_used_for_gain_calc(self):
        # Receive 1 ETH at FMV $3,000; sell later at $4,000 → gain $1,000
        self.crypto.stake_reward("ETH", "1.0", "3000", "2026-01-01")
        self.crypto.sell("ETH", "1.0", "4000", "2026-06-01")
        rows = self.crypto.realized_gains_report()
        self.assertEqual(rows[0].cost_basis_cents, 300_000)
        self.assertEqual(rows[0].realized_gain_cents, 100_000)

    def test_zero_fmv_raises(self):
        with self.assertRaises(LedgerError):
            self.crypto.stake_reward("ETH", "1.0", "0", "2026-01-01")


# ---------------------------------------------------------------------------
# Holdings report
# ---------------------------------------------------------------------------

class TestHoldingsReport(CryptoBase):
    def test_multiple_assets_listed(self):
        self.crypto.add_asset("ETH", "Ethereum", account_code="1300")
        self.crypto.buy("BTC", "1.0", "40000", "2026-01-01")
        self.crypto.buy("ETH", "10.0", "3000", "2026-01-01")
        holdings = self.crypto.holdings_report()
        codes = {h.code for h in holdings}
        self.assertIn("BTC", codes)
        self.assertIn("ETH", codes)

    def test_multiple_lots_aggregate(self):
        self.crypto.buy("BTC", "0.5", "40000", "2026-01-01")
        self.crypto.buy("BTC", "0.5", "50000", "2026-02-01")
        holdings = self.crypto.holdings_report()
        btc = next(h for h in holdings if h.code == "BTC")
        self.assertEqual(btc.quantity, Decimal("1.0"))
        # 0.5 × $40,000 = $20,000  +  0.5 × $50,000 = $25,000  → $45,000 total
        self.assertEqual(btc.cost_basis_cents, 2_000_000 + 2_500_000)


# ---------------------------------------------------------------------------
# Chain integrity through all operations
# ---------------------------------------------------------------------------

class TestChainIntegrity(CryptoBase):
    def test_chain_intact_through_full_lifecycle(self):
        self.crypto.add_asset("ETH", "Ethereum", account_code="1300")
        self.crypto.buy("BTC", "1.0", "40000", "2026-01-01")
        self.crypto.buy("ETH", "5.0", "3000",  "2026-01-15")
        self.crypto.transfer_in("BTC", "0.5", "20000", "2026-02-01")
        self.crypto.stake_reward("ETH", "0.1", "310", "2026-02-15")
        self.crypto.sell("BTC", "1.0", "50000", "2026-03-01")
        self.crypto.transfer_out("ETH", "1.0", "2026-03-15")
        result = verify_chain(self.conn)
        self.assertTrue(result.ok, result.message)


if __name__ == "__main__":
    unittest.main()
