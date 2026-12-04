from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import func

from app.models.invoice import (
    Invoice,
    InvoicePayment,
    InvoiceRefund,
    InvoiceCreditNote,
)
from app.models.financial_record import FinancialRecord, FinancialRecordPayment
from app.models.currency import CurrencySettings, CurrencyRate
from app.services.receivables_payables import build_receivables_payables
from app.services.financial_reports import cash_flow_report


def dec(value):
    try:
        return Decimal(str(value or 0))
    except Exception:
        return Decimal("0")


def _customer_name(invoice):
    data = invoice.extraction_data or {}
    if isinstance(data, dict):
        for key in ("customer_name", "customer", "buyer_name", "client_name"):
            value = data.get(key)
            if value:
                return str(value)
    return ""


def _adjusted_invoice_total(db, invoice):
    credit = db.query(func.coalesce(func.sum(InvoiceCreditNote.amount), 0)).filter(
        InvoiceCreditNote.invoice_id == invoice.id
    ).scalar()
    return max(dec(invoice.total_amount) - dec(credit), Decimal("0"))


def _invoice_net_paid(db, invoice):
    paid = db.query(func.coalesce(func.sum(InvoicePayment.amount), 0)).filter(
        InvoicePayment.invoice_id == invoice.id
    ).scalar()

    refunded = db.query(func.coalesce(func.sum(InvoiceRefund.amount), 0)).filter(
        InvoiceRefund.invoice_id == invoice.id
    ).scalar()

    return max(dec(paid) - dec(refunded), Decimal("0"))


def _base_currency(db, owner_id):
    query = db.query(CurrencySettings.base_currency).filter(
        CurrencySettings.owner_id == owner_id
    )
    value = query.scalar()
    return (value or "RSD").upper()


def _historical_rate(db, owner_id, from_currency, to_currency, on_date):
    from_currency = (from_currency or "RSD").upper()
    to_currency = (to_currency or "RSD").upper()

    if from_currency == to_currency:
        return Decimal("1")

    direct = db.query(CurrencyRate.rate).filter(
        CurrencyRate.owner_id == owner_id,
        CurrencyRate.from_currency == from_currency,
        CurrencyRate.to_currency == to_currency,
        CurrencyRate.effective_date <= on_date,
    ).order_by(CurrencyRate.effective_date.desc()).first()

    if direct and direct[0]:
        return dec(direct[0])

    inverse = db.query(CurrencyRate.rate).filter(
        CurrencyRate.owner_id == owner_id,
        CurrencyRate.from_currency == to_currency,
        CurrencyRate.to_currency == from_currency,
        CurrencyRate.effective_date <= on_date,
    ).order_by(CurrencyRate.effective_date.desc()).first()

    if inverse and inverse[0]:
        rate = dec(inverse[0])
        return Decimal("1") / rate if rate else Decimal("0")

    return None


def _to_base(db, owner_id, amount, currency, on_date, base_currency):
    rate = _historical_rate(
        db, owner_id, currency, base_currency, on_date
    )
    if rate is None:
        return None
    return amount * rate


def build_business_report(
    db,
    owner_id,
    start_date,
    end_date,
    currency=None,
    customer=None,
    supplier=None,
    category=None,
    currency_owner_id=None,
):
    if start_date > end_date:
        raise ValueError("Invalid date range")

    days = (end_date - start_date).days + 1
    previous_end = start_date - timedelta(days=1)
    previous_start = previous_end - timedelta(days=days - 1)

    fx_owner_id = currency_owner_id if currency_owner_id is not None else owner_id
    base_currency = _base_currency(db, fx_owner_id)

    def calculate(begin, finish):
        revenue = defaultdict(Decimal)
        expenses = defaultdict(Decimal)
        revenue_base = Decimal("0")
        expenses_base = Decimal("0")
        missing_fx = set()

        categories = defaultdict(lambda: {"income": Decimal("0"), "expense": Decimal("0")})
        customers = defaultdict(Decimal)
        suppliers = defaultdict(Decimal)

        invoices = db.query(Invoice).filter(
            Invoice.status == "approved",
            Invoice.invoice_date >= begin,
            Invoice.invoice_date <= finish,
        )

        records = db.query(FinancialRecord).filter(
            FinancialRecord.invoice_id.is_(None),
            FinancialRecord.record_date >= begin,
            FinancialRecord.record_date <= finish,
        )

        if owner_id is not None:
            invoices = invoices.filter(Invoice.uploaded_by == owner_id)
            records = records.filter(FinancialRecord.owner_id == owner_id)

        if currency:
            invoices = invoices.filter(Invoice.currency == currency.upper())
            records = records.filter(FinancialRecord.currency == currency.upper())

        for invoice in invoices.all():
            inv_currency = (invoice.currency or base_currency).upper()

            if invoice.direction == "outgoing":
                name = _customer_name(invoice)
                if customer and customer.lower() not in name.lower():
                    continue

                amount = _adjusted_invoice_total(db, invoice)
                revenue[inv_currency] += amount

                converted = _to_base(
                    db, fx_owner_id, amount, inv_currency,
                    invoice.invoice_date, base_currency
                )
                if converted is None:
                    missing_fx.add(inv_currency)
                else:
                    revenue_base += converted
                    if name:
                        customers[name] += converted
                    categories["Invoice Revenue"]["income"] += converted

            elif invoice.direction == "incoming":
                name = invoice.supplier_name or ""
                if supplier and supplier.lower() not in name.lower():
                    continue

                amount = _adjusted_invoice_total(db, invoice)
                expenses[inv_currency] += amount

                converted = _to_base(
                    db, fx_owner_id, amount, inv_currency,
                    invoice.invoice_date, base_currency
                )
                if converted is None:
                    missing_fx.add(inv_currency)
                else:
                    expenses_base += converted
                    if name:
                        suppliers[name] += converted
                    categories["Invoice Expense"]["expense"] += converted

        for record in records.all():
            rec_currency = (record.currency or base_currency).upper()

            if category and (record.category or "").lower() != category.lower():
                continue

            if record.record_type == "income":
                amount = dec(record.amount)
                revenue[rec_currency] += amount

                converted = _to_base(
                    db, fx_owner_id, amount, rec_currency,
                    record.record_date, base_currency
                )
                if converted is None:
                    missing_fx.add(rec_currency)
                else:
                    revenue_base += converted
                    categories[record.category or "Uncategorized"]["income"] += converted

            elif record.record_type == "expense":
                amount = dec(record.amount)
                expenses[rec_currency] += amount

                converted = _to_base(
                    db, fx_owner_id, amount, rec_currency,
                    record.record_date, base_currency
                )
                if converted is None:
                    missing_fx.add(rec_currency)
                else:
                    expenses_base += converted
                    categories[record.category or "Uncategorized"]["expense"] += converted

        return {
            "revenue": {k: str(v) for k, v in sorted(revenue.items())},
            "expenses": {k: str(v) for k, v in sorted(expenses.items())},
            "net_profit": {
                k: str(revenue[k] - expenses[k])
                for k in sorted(set(revenue) | set(expenses))
            },
            "base_currency": base_currency,
            "revenue_base": str(revenue_base),
            "expenses_base": str(expenses_base),
            "net_profit_base": str(revenue_base - expenses_base),
            "missing_fx_currencies": sorted(missing_fx),
            "incomplete": bool(missing_fx),
            "categories": {
                name: {
                    "income": str(values["income"]),
                    "expense": str(values["expense"]),
                }
                for name, values in sorted(categories.items())
            },
            "customers": {
                name: str(value)
                for name, value in sorted(customers.items())
            },
            "suppliers": {
                name: str(value)
                for name, value in sorted(suppliers.items())
            },
        }

    current = calculate(start_date, end_date)
    previous = calculate(previous_start, previous_end)

    def cash_flow(begin, finish):
        result = cash_flow_report(
            db=db,
            owner_id=owner_id,
            is_superuser=owner_id is None,
            start_date=begin,
            end_date=finish,
            currency=currency,
        )

        by_currency = defaultdict(lambda: {
            "inflow": Decimal("0"),
            "outflow": Decimal("0"),
            "net": Decimal("0"),
        })

        for account in result.get("accounts", []):
            cur = (account.get("currency") or base_currency).upper()
            by_currency[cur]["inflow"] += dec(account.get("period_inflow"))
            by_currency[cur]["outflow"] += dec(account.get("period_outflow"))
            by_currency[cur]["net"] += dec(account.get("period_net"))

        return {
            cur: {
                "inflow": str(values["inflow"]),
                "outflow": str(values["outflow"]),
                "net": str(values["net"]),
            }
            for cur, values in sorted(by_currency.items())
        }

    current_cash_flow = cash_flow(start_date, end_date)
    previous_cash_flow = cash_flow(previous_start, previous_end)

    monthly_trend = []
    cursor = date(start_date.year, start_date.month, 1)

    while cursor <= end_date:
        if cursor.month == 12:
            month_end = date(cursor.year, 12, 31)
        else:
            month_end = date(cursor.year, cursor.month + 1, 1) - timedelta(days=1)

        month_end = min(month_end, end_date)
        month_data = calculate(cursor, month_end)

        monthly_trend.append({
            "month": cursor.strftime("%Y-%m"),
            "revenue_base": month_data["revenue_base"],
            "expenses_base": month_data["expenses_base"],
            "net_profit_base": month_data["net_profit_base"],
        })

        if cursor.month == 12:
            cursor = date(cursor.year + 1, 1, 1)
        else:
            cursor = date(cursor.year, cursor.month + 1, 1)

    position = build_receivables_payables(
        db,
        owner_id=owner_id,
        as_of=end_date,
    )

    return {
        "period": {
            "start_date": start_date.isoformat(),
            "end_date": end_date.isoformat(),
            "previous_start_date": previous_start.isoformat(),
            "previous_end_date": previous_end.isoformat(),
        },
        "base_currency": base_currency,
        "current": current,
        "previous": previous,
        "cash_flow": current_cash_flow,
        "previous_cash_flow": previous_cash_flow,
        "monthly_trend": monthly_trend,
        "position": position,
        "filters": {
            "currency": currency,
            "customer": customer,
            "supplier": supplier,
            "category": category,
        },
        "note": (
            "Approved invoices and standalone financial records are included. "
            "Invoice-linked financial records are excluded to prevent double counting. "
            "Historical exchange rates are used by transaction date. "
            "FX gains and losses are excluded from ordinary revenue and expenses."
        ),
    }
