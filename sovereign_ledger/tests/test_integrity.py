"""Tests for the tamper-evident hash-chain (sovereign_ledger.integrity)."""

import unittest

from sovereign_ledger import db as _db
from sovereign_ledger.ledger import Ledger
from sovereign_ledger.models import JournalEntry, JournalLine
from sovereign_ledger.integrity import verify_chain, compute_entry_hash, GENESIS_HASH


class IntegrityBase(unittest.TestCase):
    def setUp(self):
        self.conn = _db.get_connection(":memory:")
        _db.initialize_schema(self.conn)
        _db.seed_chart_of_accounts(self.conn)
        self.ledger = Ledger(self.conn)

    def tearDown(self):
        self.conn.close()

    def _post(self, date="2026-01-01", amount=100_000):
        cash_id  = self.ledger.get_account("1010").id
        stock_id = self.ledger.get_account("3100").id
        return self.ledger.post_entry(JournalEntry(
            entry_date=date,
            description="Test entry",
            lines=[
                JournalLine(account_id=cash_id,  debit_cents=amount, credit_cents=0),
                JournalLine(account_id=stock_id, debit_cents=0, credit_cents=amount),
            ],
        ))


class TestVerifyChainEmpty(IntegrityBase):
    def test_empty_ledger_ok(self):
        result = verify_chain(self.conn)
        self.assertTrue(result.ok)
        self.assertEqual(result.total_entries, 0)
        self.assertIsNone(result.first_tampered_id)


class TestChainHashSet(IntegrityBase):
    def test_entry_receives_64_char_hash(self):
        entry = self._post()
        row = self.conn.execute(
            "SELECT chain_hash FROM journal_entries WHERE id = ?", (entry.id,)
        ).fetchone()
        self.assertIsNotNone(row["chain_hash"])
        self.assertEqual(len(row["chain_hash"]), 64)

    def test_chain_hash_exposed_on_entry_object(self):
        entry = self._post()
        self.assertEqual(len(entry.chain_hash), 64)

    def test_first_entry_uses_genesis_hash(self):
        entry = self._post()
        lines = self.conn.execute(
            "SELECT id, account_id, debit, credit, memo FROM journal_lines "
            "WHERE journal_entry_id = ? ORDER BY id",
            (entry.id,),
        ).fetchall()
        posted_at = self.conn.execute(
            "SELECT posted_at FROM journal_entries WHERE id = ?", (entry.id,)
        ).fetchone()["posted_at"]

        expected = compute_entry_hash(
            entry_id=entry.id,
            entry_date=entry.entry_date,
            description=entry.description,
            reference=entry.reference,
            posted_at=posted_at,
            lines=[dict(ln) for ln in lines],
            prev_hash=GENESIS_HASH,
        )
        stored = self.conn.execute(
            "SELECT chain_hash FROM journal_entries WHERE id = ?", (entry.id,)
        ).fetchone()["chain_hash"]
        self.assertEqual(stored, expected)

    def test_second_entry_chains_from_first(self):
        e1 = self._post("2026-01-01")
        e2 = self._post("2026-01-02")
        # e2's prev_hash should equal e1's chain_hash
        hashes = {
            r["id"]: r["chain_hash"]
            for r in self.conn.execute(
                "SELECT id, chain_hash FROM journal_entries ORDER BY id"
            ).fetchall()
        }
        lines2 = self.conn.execute(
            "SELECT id, account_id, debit, credit, memo FROM journal_lines "
            "WHERE journal_entry_id = ? ORDER BY id",
            (e2.id,),
        ).fetchall()
        posted_at2 = self.conn.execute(
            "SELECT posted_at FROM journal_entries WHERE id = ?", (e2.id,)
        ).fetchone()["posted_at"]
        expected = compute_entry_hash(
            entry_id=e2.id,
            entry_date=e2.entry_date,
            description=e2.description,
            reference=e2.reference,
            posted_at=posted_at2,
            lines=[dict(ln) for ln in lines2],
            prev_hash=hashes[e1.id],
        )
        self.assertEqual(hashes[e2.id], expected)


class TestVerifyChainIntact(IntegrityBase):
    def test_single_entry_verifies(self):
        self._post()
        result = verify_chain(self.conn)
        self.assertTrue(result.ok)
        self.assertEqual(result.total_entries, 1)

    def test_five_entries_verify(self):
        for i in range(5):
            self._post(f"2026-01-{i + 1:02d}")
        result = verify_chain(self.conn)
        self.assertTrue(result.ok)
        self.assertEqual(result.total_entries, 5)


class TestTamperDetection(IntegrityBase):
    def test_tampered_description_detected(self):
        e1 = self._post("2026-01-01")
        self._post("2026-01-02")
        self.conn.execute(
            "UPDATE journal_entries SET description = 'TAMPERED' WHERE id = ?",
            (e1.id,),
        )
        self.conn.commit()
        result = verify_chain(self.conn)
        self.assertFalse(result.ok)
        self.assertEqual(result.first_tampered_id, e1.id)

    def test_tampered_line_amount_detected(self):
        e1 = self._post("2026-01-01")
        self._post("2026-01-02")
        # Only touch the DR line — updating the CR line's debit would trigger the
        # CHECK(debit=0 OR credit=0) constraint before we can even test detection.
        self.conn.execute(
            "UPDATE journal_lines SET debit = 999999 "
            "WHERE journal_entry_id = ? AND debit > 0",
            (e1.id,),
        )
        self.conn.commit()
        result = verify_chain(self.conn)
        self.assertFalse(result.ok)
        self.assertEqual(result.first_tampered_id, e1.id)

    def test_tampered_middle_entry_pins_correctly(self):
        self._post("2026-01-01")
        e2 = self._post("2026-01-02")
        self._post("2026-01-03")
        self.conn.execute(
            "UPDATE journal_entries SET description = 'HACKED' WHERE id = ?",
            (e2.id,),
        )
        self.conn.commit()
        result = verify_chain(self.conn)
        self.assertFalse(result.ok)
        self.assertEqual(result.first_tampered_id, e2.id)

    def test_tampered_last_entry_detected(self):
        self._post("2026-01-01")
        self._post("2026-01-02")
        e3 = self._post("2026-01-03")
        self.conn.execute(
            "UPDATE journal_entries SET reference = 'FORGED' WHERE id = ?",
            (e3.id,),
        )
        self.conn.commit()
        result = verify_chain(self.conn)
        self.assertFalse(result.ok)
        self.assertEqual(result.first_tampered_id, e3.id)

    def test_chain_hash_field_itself_tampered_detected(self):
        """Replacing chain_hash with a fake value still breaks verification."""
        e1 = self._post("2026-01-01")
        self._post("2026-01-02")
        self.conn.execute(
            "UPDATE journal_entries SET chain_hash = ? WHERE id = ?",
            ("a" * 64, e1.id),
        )
        self.conn.commit()
        result = verify_chain(self.conn)
        self.assertFalse(result.ok)


if __name__ == "__main__":
    unittest.main()
