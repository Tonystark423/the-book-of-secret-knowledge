"""Tests for sovereign_ledger.models."""

import unittest
from decimal import Decimal

from sovereign_ledger.models import cents_to_decimal, decimal_to_cents


class TestCentsToDecimal(unittest.TestCase):
    def test_one_cent(self):
        self.assertEqual(cents_to_decimal(1), Decimal("0.01"))

    def test_one_hundred_cents(self):
        self.assertEqual(cents_to_decimal(100), Decimal("1.00"))

    def test_large_amount(self):
        self.assertEqual(cents_to_decimal(999999), Decimal("9999.99"))

    def test_zero(self):
        self.assertEqual(cents_to_decimal(0), Decimal("0.00"))


class TestDecimalToCents(unittest.TestCase):
    def test_integer_string(self):
        self.assertEqual(decimal_to_cents("10000"), 1000000)

    def test_decimal_string(self):
        self.assertEqual(decimal_to_cents("1500.00"), 150000)

    def test_float(self):
        self.assertEqual(decimal_to_cents(9.99), 999)

    def test_decimal_object(self):
        self.assertEqual(decimal_to_cents(Decimal("250.50")), 25050)

    def test_zero(self):
        self.assertEqual(decimal_to_cents("0.00"), 0)

    def test_negative_raises(self):
        with self.assertRaises(ValueError):
            decimal_to_cents("-5.00")

    def test_too_many_decimal_places_raises(self):
        with self.assertRaises(ValueError):
            decimal_to_cents("0.001")

    def test_three_decimal_places_raises(self):
        with self.assertRaises(ValueError):
            decimal_to_cents("1.999")


if __name__ == "__main__":
    unittest.main()
