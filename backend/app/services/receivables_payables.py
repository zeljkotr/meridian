from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.invoice import (
    Invoice,
    InvoicePayment,
    InvoiceRefund,
    InvoiceCreditNote,
    InvoiceAdvanceAllocation,
)

AGING_BUCKETS = ("current", "1_30", "31_60", "61_90", "over_90", "undated")
ZERO = Decimal("0")
BALANCE_EPSILON = Decimal("0.005")


def _decimal(value: Any) -> Decimal:
    if value is None:
        return ZERO
    return Decimal(str(value))


def _as_date(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    return value


def _aging(due_date, as_of: date) -> tuple[str, int]:
    due_date = _as_date(due_date)
    if due_date is None:
        return "undated", 0

    days = max(0, (as_of - due_date).days)
    if days == 0:
        return "current", 0
    if days <= 30:
        return "1_30", days
    if days <= 60:
        return "31_60", days
    if days <= 90:
        return "61_90", days
    return "over_90", days


def _invoice_status(outstanding: Decimal, due_date, as_of: date) -> str:
    if outstanding <= BALANCE_EPSILON:
        return "paid"
    due_date = _as_date(due_date)
    if due_date is not None and due_date < as_of:
        return "overdue"
    return "open"


def _currency(invoice: Invoice) -> str:
    return str(getattr(invoice, "currency", None) or "").strip().upper() or "N/A"


def _party(invoice: Invoice) -> str:
    return (
        getattr(invoice, "customer_name", None)
        or getattr(invoice, "supplier_name", None)
        or getattr(invoice, "counterparty", None)
        or getattr(invoice, "vendor_name", None)
        or "—"
    )


def _summary(items: list[dict[str, Any]], direction: str) -> dict[str, Any]:
    selected = [item for item in items if item["direction"] == direction]
    by_currency: dict[str, dict[str, str]] = {}

    for item in selected:
        currency = item["currency"]
        values = by_currency.setdefault(currency, {
            "invoiced": ZERO,
            "paid": ZERO,
            "outstanding": ZERO,
            "overdue": ZERO,
        })
        values["invoiced"] += _decimal(item["total"])
        values["paid"] += _decimal(item["paid"])
        values["outstanding"] += _decimal(item["outstanding"])
        if item["status"] == "overdue":
            values["overdue"] += _decimal(item["outstanding"])

    normalized = {
        currency: {key: str(value) for key, value in values.items()}
        for currency, values in sorted(by_currency.items())
    }

    # Legacy scalar fields are only meaningful when exactly one currency exists.
    legacy = next(iter(normalized.values())) if len(normalized) == 1 else None

    return {
        "invoiced": legacy["invoiced"] if legacy else None,
        "paid": legacy["paid"] if legacy else None,
        "outstanding": legacy["outstanding"] if legacy else None,
        "overdue": legacy["overdue"] if legacy else None,
        "open_count": sum(1 for item in selected if item["status"] == "open"),
        "overdue_count": sum(1 for item in selected if item["status"] == "overdue"),
        "paid_count": sum(1 for item in selected if item["status"] == "paid"),
        "by_currency": normalized,
    }


def build_receivables_payables(
    db: Session,
    *,
    owner_id: int | None = None,
    direction: str | None = None,
    status: str | None = None,
    aging: str | None = None,
    search: str | None = None,
    as_of: date | None = None,
) -> dict[str, Any]:
    from app.services.currency import get_base_currency, convert_amount

    as_of = as_of or date.today()

    def transaction_rows(model, date_field):
        rows = db.query(
            model.invoice_id,
            model.amount,
            getattr(model, date_field),
        ).all()
        result = {}
        for invoice_id, amount, transaction_date in rows:
            result.setdefault(invoice_id, []).append((amount, transaction_date))
        return result

    payment_rows = transaction_rows(InvoicePayment, "paid_at")
    refund_rows = transaction_rows(InvoiceRefund, "refunded_at")
    credit_rows = transaction_rows(InvoiceCreditNote, "issued_at")
    advance_rows = transaction_rows(InvoiceAdvanceAllocation, "allocated_at")

    query = db.query(Invoice).filter(Invoice.status == "approved")
    if owner_id is not None:
        query = query.filter(Invoice.uploaded_by == owner_id)

    invoices = query.order_by(Invoice.due_date.asc(), Invoice.id.asc()).all()
    all_items: list[dict[str, Any]] = []
    missing_rates: list[dict[str, Any]] = []

    def normalized_date(value, fallback):
        value = _as_date(value)
        return value or fallback

    def convert(value, source_currency, base_currency, transaction_date):
        amount = _decimal(value)
        if source_currency == base_currency:
            return amount
        converted, _rate = convert_amount(
            db,
            invoice.uploaded_by,
            amount,
            source_currency,
            base_currency,
            transaction_date,
        )
        return _decimal(converted)

    for invoice in invoices:
        source_currency = _currency(invoice)
        invoice_date = normalized_date(
            invoice.invoice_date,
            normalized_date(invoice.created_at, as_of),
        )
        base_currency = get_base_currency(db, invoice.uploaded_by)

        if not source_currency or source_currency == "N/A":
            missing_rates.append({
                "invoice_id": invoice.id,
                "invoice_number": invoice.invoice_number or str(invoice.id),
                "source_currency": source_currency,
                "base_currency": base_currency,
                "reason": "Invoice currency is missing.",
            })
            continue

        try:
            original_total = _decimal(invoice.total_amount)
            converted_total = convert(
                original_total, source_currency, base_currency, invoice_date
            )

            original_credits = ZERO
            converted_credits = ZERO
            for amount, transaction_date in credit_rows.get(invoice.id, []):
                tx_date = normalized_date(transaction_date, invoice_date)
                original_credits += _decimal(amount)
                converted_credits += convert(
                    amount, source_currency, base_currency, tx_date
                )

            original_payments = ZERO
            converted_payments = ZERO
            for amount, transaction_date in payment_rows.get(invoice.id, []):
                tx_date = normalized_date(transaction_date, invoice_date)
                original_payments += _decimal(amount)
                converted_payments += convert(
                    amount, source_currency, base_currency, tx_date
                )

            original_refunds = ZERO
            converted_refunds = ZERO
            for amount, transaction_date in refund_rows.get(invoice.id, []):
                tx_date = normalized_date(transaction_date, invoice_date)
                original_refunds += _decimal(amount)
                converted_refunds += convert(
                    amount, source_currency, base_currency, tx_date
                )

            original_advances = ZERO
            converted_advances = ZERO
            for amount, transaction_date in advance_rows.get(invoice.id, []):
                tx_date = normalized_date(transaction_date, invoice_date)
                original_advances += _decimal(amount)
                converted_advances += convert(
                    amount, source_currency, base_currency, tx_date
                )

        except ValueError as exc:
            missing_rates.append({
                "invoice_id": invoice.id,
                "invoice_number": invoice.invoice_number or str(invoice.id),
                "source_currency": source_currency,
                "base_currency": base_currency,
                "reason": str(exc),
            })
            continue

        adjusted_original_total = max(ZERO, original_total - original_credits)
        adjusted_total = max(ZERO, converted_total - converted_credits)

        original_net_paid = original_payments - original_refunds + original_advances
        net_paid = converted_payments - converted_refunds + converted_advances

        original_outstanding = max(ZERO, adjusted_original_total - original_net_paid)
        outstanding = max(ZERO, adjusted_total - net_paid)

        due = _as_date(invoice.due_date)
        bucket, overdue_days = _aging(due, as_of)
        invoice_state = _invoice_status(outstanding, due, as_of)

        all_items.append({
            "id": invoice.id,
            "direction": invoice.direction,
            "invoice_number": invoice.invoice_number or str(invoice.id),
            "party": _party(invoice),
            "invoice_date": invoice.invoice_date,
            "due_date": due,
            "currency": base_currency,
            "base_currency": base_currency,
            "original_currency": source_currency,
            "total": str(adjusted_total),
            "original_total": str(adjusted_original_total),
            "credit_notes": str(converted_credits),
            "original_credit_notes": str(original_credits),
            "paid": str(net_paid),
            "original_paid": str(original_net_paid),
            "outstanding": str(outstanding),
            "original_outstanding": str(original_outstanding),
            "aging": bucket,
            "overdue_days": overdue_days,
            "status": invoice_state,
        })

    summary = {
        "receivables": _summary(all_items, "outgoing"),
        "payables": _summary(all_items, "incoming"),
    }

    aging_summary: dict[str, dict[str, dict[str, str]]] = {}
    for bucket in AGING_BUCKETS:
        aging_summary[bucket] = {"receivables": {}, "payables": {}}
        for direction_name, key in (("outgoing", "receivables"), ("incoming", "payables")):
            totals: dict[str, Decimal] = {}
            for item in all_items:
                if item["direction"] == direction_name and item["aging"] == bucket:
                    currency = item["currency"]
                    totals[currency] = totals.get(currency, ZERO) + _decimal(item["outstanding"])
            aging_summary[bucket][key] = {
                currency: str(value) for currency, value in sorted(totals.items())
            }

    needle = (search or "").strip().casefold()
    filtered = []
    for item in all_items:
        if direction and item["direction"] != direction:
            continue
        if status and item["status"] != status.casefold():
            continue
        if aging and item["aging"] != aging:
            continue
        if needle and needle not in item["party"].casefold() and needle not in item["invoice_number"].casefold():
            continue
        filtered.append(item)

    return {
        "as_of": as_of.isoformat(),
        "base_currency": (
            get_base_currency(db, owner_id)
            if owner_id is not None
            else None
        ),
        "summary": summary,
        "aging": aging_summary,
        "items": filtered,
        "total_items": len(all_items),
        "filtered_items": len(filtered),
        "missing_rates": missing_rates,
        "incomplete": bool(missing_rates),
    }
