import unittest
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace

from app.services.receivables_payables import (
    _aging,
    _invoice_status,
    _summary,
    build_receivables_payables,
)


class ReceivablesPayablesCalculationTests(unittest.TestCase):
    def test_missing_due_date_is_undated_not_current(self):
        self.assertEqual(_aging(None, date(2026, 11, 25)), ("undated", 0))

    def test_datetime_due_date_is_supported(self):
        self.assertEqual(
            _aging(datetime(2026, 11, 1, 12), date(2026, 11, 25)),
            ("1_30", 24),
        )

    def test_aging_boundaries(self):
        today = date(2026, 11, 25)
        self.assertEqual(_aging(date(2026, 11, 25), today), ("current", 0))
        self.assertEqual(_aging(date(2026, 10, 26), today), ("1_30", 30))
        self.assertEqual(_aging(date(2026, 9, 25), today), ("61_90", 61))
        self.assertEqual(_aging(date(2026, 8, 27), today), ("61_90", 90))
        self.assertEqual(_aging(date(2026, 8, 26), today), ("over_90", 91))

    def test_missing_due_date_never_becomes_overdue(self):
        self.assertEqual(_invoice_status(Decimal("10"), None, date(2026, 11, 25)), "open")

    def test_overdue_requires_outstanding_balance(self):
        today = date(2026, 11, 25)
        due = date(2026, 11, 1)
        self.assertEqual(_invoice_status(Decimal("0"), due, today), "paid")
        self.assertEqual(_invoice_status(Decimal("10"), due, today), "overdue")

    def test_summary_keeps_currencies_separate(self):
        items = [
            {"direction": "outgoing", "currency": "EUR", "total": "100", "paid": "20",
             "outstanding": "80", "status": "overdue"},
            {"direction": "outgoing", "currency": "RSD", "total": "12000", "paid": "2000",
             "outstanding": "10000", "status": "open"},
        ]
        result = _summary(items, "outgoing")
        self.assertIsNone(result["outstanding"])
        self.assertEqual(result["by_currency"]["EUR"]["outstanding"], "80")
        self.assertEqual(result["by_currency"]["RSD"]["outstanding"], "10000")
        self.assertEqual(result["overdue_count"], 1)

    def test_single_currency_preserves_legacy_scalar_summary(self):
        items = [
            {"direction": "incoming", "currency": "EUR", "total": "100", "paid": "25",
             "outstanding": "75", "status": "open"},
        ]
        result = _summary(items, "incoming")
        self.assertEqual(result["outstanding"], "75")
        self.assertEqual(result["by_currency"]["EUR"]["outstanding"], "75")


if __name__ == "__main__":
    unittest.main()
