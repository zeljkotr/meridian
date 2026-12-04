import json
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.financial_record import FinancialRecord
from app.models.invoice import Invoice, InvoicePayment, InvoiceRefund, InvoiceCreditNote
from app.models.office_record import OfficeRecord
from app.services.currency import get_base_currency, convert_amount


def _money(value):
    try:
        return Decimal(str(value or 0))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal("0")


def _json_data(value):
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            result = json.loads(value)
            return result if isinstance(result, dict) else {}
        except (ValueError, TypeError):
            return {}
    return {}


def _invoice_customer_name(invoice):
    data = _json_data(invoice.extraction_data)
    for key in ("customer_name", "customer", "buyer_name", "client_name"):
        value = data.get(key)
        if value:
            return str(value).strip()
    return ""


def _customer_names(customer):
    data = customer.data or {}
    return {
        value.casefold()
        for value in (
            str(customer.title or "").strip(),
            str(data.get("company") or "").strip(),
        )
        if value
    }



def _invoice_financials(db: Session, invoices, missing_rates):
    """Convert invoice totals and their financial transactions to owner base currency."""
    invoice_list = list(invoices)
    ids = [item.id for item in invoice_list]
    if not ids:
        return {}

    payments = db.query(InvoicePayment).filter(
        InvoicePayment.invoice_id.in_(ids)
    ).order_by(InvoicePayment.paid_at, InvoicePayment.id).all()

    refunds = db.query(InvoiceRefund).filter(
        InvoiceRefund.invoice_id.in_(ids)
    ).order_by(InvoiceRefund.refunded_at, InvoiceRefund.id).all()

    credits = db.query(InvoiceCreditNote).filter(
        InvoiceCreditNote.invoice_id.in_(ids)
    ).order_by(InvoiceCreditNote.issued_at, InvoiceCreditNote.id).all()

    transactions = {
        invoice.id: {"paid": [], "refunded": [], "credited": []}
        for invoice in invoice_list
    }

    for row in payments:
        transactions[row.invoice_id]["paid"].append(
            (row.amount, row.currency, row.paid_at)
        )
    for row in refunds:
        transactions[row.invoice_id]["refunded"].append(
            (row.amount, row.currency, row.refunded_at)
        )
    for row in credits:
        transactions[row.invoice_id]["credited"].append(
            (row.amount, row.currency, row.issued_at)
        )

    result = {}
    for invoice in invoice_list:
        owner_id = invoice.uploaded_by
        base = get_base_currency(db, owner_id)
        currency = (invoice.currency or "RSD").upper()
        invoice_date = (
            invoice.invoice_date
            or (invoice.created_at.date() if invoice.created_at else date.today())
        )

        values = {
            "total": Decimal("0"),
            "paid": Decimal("0"),
            "refunded": Decimal("0"),
            "credited": Decimal("0"),
            "base_currency": base,
            "complete": True,
        }

        entries = [
            ("total", invoice.total_amount, currency, invoice_date, "invoice"),
        ]
        for key in ("paid", "refunded", "credited"):
            purpose = {
                "paid": "payment",
                "refunded": "refund",
                "credited": "credit_note",
            }[key]
            for amount, transaction_currency, transaction_date in transactions[invoice.id][key]:
                entries.append((
                    key,
                    amount,
                    (transaction_currency or currency).upper(),
                    transaction_date.date() if hasattr(transaction_date, "date") else transaction_date,
                    purpose,
                ))

        for key, amount, source_currency, on_date, purpose in entries:
            try:
                converted, _ = convert_amount(
                    db, owner_id, amount, source_currency, base, on_date
                )
                values[key] += converted
            except (ValueError, TypeError):
                values["complete"] = False
                missing_rates.append({
                    "invoice_id": invoice.id,
                    "currency": source_currency,
                    "base_currency": base,
                    "date": on_date.isoformat() if on_date else None,
                    "purpose": purpose,
                })

        result[invoice.id] = values

    return result




def _invoice_totals(invoice, amounts):
    total = max(
        amounts.get("total", _money(invoice.total_amount)) - amounts["credited"],
        Decimal("0"),
    )
    paid = max(amounts["paid"] - amounts["refunded"], Decimal("0"))
    paid = min(paid, total)
    return total, paid, max(total - paid, Decimal("0"))



def customer_profile(db: Session, customer: OfficeRecord, user):
    names = _customer_names(customer)
    owner_id = customer.owner_id

    # A customer profile is always restricted to the customer's owner,
    # including when an administrator opens the profile.
    invoices = db.query(Invoice).filter(
        Invoice.direction == "outgoing",
        Invoice.uploaded_by == owner_id,
    ).order_by(Invoice.invoice_date.desc(), Invoice.id.desc()).all()

    matched = [
        invoice for invoice in invoices
        if (name := _invoice_customer_name(invoice))
        and name.casefold() in names
    ]
    missing_rates = []
    amounts = _invoice_financials(db, matched, missing_rates)

    revenue = defaultdict(lambda: Decimal("0"))
    collected = defaultdict(lambda: Decimal("0"))
    outstanding = defaultdict(lambda: Decimal("0"))
    overdue_count = 0
    revenue_by_period = defaultdict(lambda: Decimal("0"))
    invoice_rows = []

    for invoice in matched:
        financial = amounts[invoice.id]
        total, paid, balance = _invoice_totals(invoice, financial)
        currency = financial["base_currency"]
        if invoice.status == "approved" and financial["complete"]:
            revenue[currency] += total
            collected[currency] += paid
            outstanding[currency] += balance
            if invoice.due_date and invoice.due_date < date.today() and balance > 0:
                overdue_count += 1
            if invoice.invoice_date:
                revenue_by_period[
                    (invoice.invoice_date.strftime("%Y-%m"), currency)
                ] += total

        invoice_rows.append({
            "id": invoice.id,
            "invoice_number": invoice.invoice_number,
            "customer_name": _invoice_customer_name(invoice),
            "invoice_date": invoice.invoice_date.isoformat() if invoice.invoice_date else None,
            "due_date": invoice.due_date.isoformat() if invoice.due_date else None,
            "currency": currency if financial["complete"] else (invoice.currency or "RSD").upper(),
            "base_currency": currency,
            "original_currency": (invoice.currency or "RSD").upper(),
            "original_total_amount": str(invoice.total_amount),
            "total_amount": str(total) if financial["complete"] else str(invoice.total_amount),
            "paid_amount": str(paid) if financial["complete"] else None,
            "outstanding_amount": str(balance) if financial["complete"] else None,
            "fx_complete": financial["complete"],
            "status": invoice.status,
            "payment_status": invoice.payment_status,
        })

    documents = db.query(OfficeRecord).filter(
        OfficeRecord.kind == "documents",
        OfficeRecord.owner_id == owner_id,
    ).order_by(OfficeRecord.updated_at.desc()).all()

    document_rows = []
    for document in documents:
        data = document.data or {}
        if str(data.get("customer_id", "")) == str(customer.id):
            document_rows.append({
                "id": document.id,
                "title": document.title,
                "status": document.status,
                "document_type": data.get("document_type", ""),
                "document_number": data.get("document_number", ""),
                "document_date": data.get("document_date"),
                "total_amount": data.get("total_amount"),
                "currency": data.get("currency"),
                "updated_at": document.updated_at.isoformat() if document.updated_at else None,
            })

    financial_records = db.query(FinancialRecord).filter(
        FinancialRecord.owner_id == owner_id,
        FinancialRecord.counterparty.isnot(None),
    ).order_by(
        FinancialRecord.record_date.desc(), FinancialRecord.id.desc()
    ).all()

    transactions = [{
        "id": record.id,
        "record_type": record.record_type,
        "record_date": record.record_date.isoformat() if record.record_date else None,
        "amount": str(record.amount),
        "currency": record.currency,
        "category": record.category,
        "counterparty": record.counterparty,
        "description": record.description,
        "document_number": record.document_number,
    } for record in financial_records
      if (record.counterparty or "").strip().casefold() in names]

    return {
        "customer": {
            "id": customer.id,
            "title": customer.title,
            "status": customer.status,
            "data": customer.data or {},
            "notes": customer.notes,
            "created_at": customer.created_at.isoformat() if customer.created_at else None,
            "updated_at": customer.updated_at.isoformat() if customer.updated_at else None,
        },
        "financial_summary": {
            "base_currency": get_base_currency(db, owner_id),
            "missing_rates": missing_rates,
            "incomplete": bool(missing_rates),
            "revenue": {key: str(value) for key, value in revenue.items()},
            "collected": {key: str(value) for key, value in collected.items()},
            "outstanding": {key: str(value) for key, value in outstanding.items()},
            "invoice_count": len(matched),
            "overdue_invoice_count": overdue_count,
            "revenue_by_period": [
                {"period": period, "currency": currency, "amount": str(amount)}
                for (period, currency), amount in sorted(revenue_by_period.items())
            ],
        },
        "invoices": invoice_rows,
        "documents": document_rows,
        "transactions": transactions,
        "matching_policy": (
            "Documents are linked by customer ID. Invoices and financial records "
            "are matched by exact customer name and restricted to the customer owner, "
            "because the current database schema has no customer foreign key for them."
        ),
    }


def customer_dashboard(db: Session, user):
    query = db.query(OfficeRecord).filter(OfficeRecord.kind == "customers")
    if not user.is_superuser:
        query = query.filter(OfficeRecord.owner_id == user.id)

    customers = query.order_by(
        OfficeRecord.created_at.desc(), OfficeRecord.id.desc()
    ).all()

    counts = {
        "total": len(customers),
        "active": sum(item.status == "active" for item in customers),
        "inactive": sum(item.status == "inactive" for item in customers),
        "prospects": sum(item.status == "prospect" for item in customers),
    }

    recent = [{
        "id": item.id,
        "title": item.title,
        "status": item.status,
        "company": (item.data or {}).get("company", ""),
        "email": (item.data or {}).get("email", ""),
        "created_at": item.created_at.isoformat() if item.created_at else None,
    } for item in customers[:8]]

    # One invoice query and three grouped payment queries for the entire dashboard.
    owners = {item.owner_id for item in customers}
    invoices = []
    if owners:
        invoices = db.query(Invoice).filter(
            Invoice.direction == "outgoing",
            Invoice.uploaded_by.in_(owners),
        ).all()

    customer_index = {}
    for customer in customers:
        for name in _customer_names(customer):
            customer_index[(customer.owner_id, name)] = customer

    matched_by_customer = defaultdict(list)
    for invoice in invoices:
        name = _invoice_customer_name(invoice)
        customer = customer_index.get((invoice.uploaded_by, name.casefold())) if name else None
        if customer:
            matched_by_customer[customer.id].append(invoice)

    missing_rates = []
    all_matched_invoices = [
        invoice for group in matched_by_customer.values() for invoice in group
    ]
    amounts = _invoice_financials(db, all_matched_invoices, missing_rates)

    totals = defaultdict(lambda: Decimal("0"))
    top_customers = []
    for customer in customers:
        customer_totals = defaultdict(lambda: Decimal("0"))
        for invoice in matched_by_customer.get(customer.id, []):
            if invoice.status != "approved":
                continue
            financial = amounts[invoice.id]
            if not financial["complete"]:
                continue
            total, _, _ = _invoice_totals(invoice, financial)
            currency = financial["base_currency"]
            customer_totals[currency] += total
            totals[currency] += total

        for currency, amount in customer_totals.items():
            top_customers.append({
                "id": customer.id,
                "customer": customer.title,
                "currency": currency,
                "amount": str(amount),
            })

    top_customers.sort(key=lambda item: _money(item["amount"]), reverse=True)

    activity = [{
        "id": item.id,
        "customer": item.title,
        "status": item.status,
        "created_at": item.created_at.isoformat() if item.created_at else None,
        "updated_at": item.updated_at.isoformat() if item.updated_at else None,
    } for item in sorted(
        customers,
        key=lambda item: item.updated_at or item.created_at,
        reverse=True,
    )[:8]]

    return {
        **counts,
        "recent_customers": recent,
        "missing_rates": missing_rates,
        "incomplete": bool(missing_rates),
        "revenue_by_currency": [
            {"currency": currency, "amount": str(amount)}
            for currency, amount in sorted(totals.items())
        ],
        "top_customers": top_customers[:10],
        "customer_activity": activity,
    }
