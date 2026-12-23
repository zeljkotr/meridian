#!/usr/bin/env python3
"""Add clearly marked, idempotent MERIDIAN demo data for one existing user."""

import argparse
import hashlib
import json
from datetime import date, timedelta
from decimal import Decimal

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.database import SessionLocal
from app.models.user import User
from app.models.financial_record import FinancialRecord
from app.models.office_record import OfficeRecord
from app.models.supplier import InventorySupplier
from app.models.inventory import (
    InventoryProduct,
    InventoryWarehouse,
    InventoryStockBalance,
)
from app.services.currency import get_base_currency

MARKER = "MERIDIAN-DEMO"


def fingerprint(record_type, record_date, amount, currency, category,
                counterparty, document_number):
    data = {
        "record_type": record_type,
        "record_date": record_date.isoformat(),
        "amount": str(amount),
        "currency": currency.upper(),
        "category": category.strip().lower(),
        "counterparty": (counterparty or "").strip().lower(),
        "document_number": (document_number or "").strip().lower(),
        "invoice_id": None,
    }
    raw = json.dumps(data, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def month_offset(anchor, offset):
    index = anchor.year * 12 + anchor.month - 1 + offset
    return date(index // 12, index % 12 + 1, 1)


def add_office_record(db, owner_id, kind, title, status, data, notes):
    existing = db.query(OfficeRecord.id).filter(
        OfficeRecord.owner_id == owner_id,
        OfficeRecord.kind == kind,
        OfficeRecord.title == title,
    ).first()
    if existing:
        return False
    db.add(OfficeRecord(
        owner_id=owner_id,
        kind=kind,
        title=title,
        status=status,
        data=data,
        notes=notes,
    ))
    return True


def seed(user_id):
    counts = {
        "financial_records": 0,
        "customers": 0,
        "leads": 0,
        "tasks": 0,
        "documents": 0,
        "suppliers": 0,
        "warehouses": 0,
        "products": 0,
        "stock_balances": 0,
    }

    with SessionLocal() as db:
        with db.begin():
            user = db.query(User).filter(User.id == user_id).first()
            if user is None:
                raise ValueError(f"User ID {user_id} does not exist.")
            if not user.is_active:
                raise ValueError(f"User ID {user_id} is inactive.")

            currency = get_base_currency(db, user.id).upper()
            today = date.today()

            # 12 months x 10 income + 10 expense records = 240.
            income_categories = [
                "Product Sales", "Consulting", "Subscriptions",
                "Professional Services", "Maintenance",
            ]
            expense_categories = [
                "Operations", "Marketing", "Software", "Logistics",
                "Office Expenses",
            ]

            for month_index in range(-11, 1):
                month_start = month_offset(today, month_index)
                for kind, categories, base in (
                    ("income", income_categories, 1800),
                    ("expense", expense_categories, 650),
                ):
                    for item_index in range(10):
                        amount = Decimal(
                            base + ((month_index + 12) * 137)
                            + (item_index * 193)
                            + (item_index % 3) * 47
                        ).quantize(Decimal("0.01"))
                        record_date = min(
                            month_start + timedelta(days=item_index),
                            today,
                        )
                        category = categories[item_index % len(categories)]
                        counterparty = (
                            f"{MARKER} {'Customer' if kind == 'income' else 'Vendor'} "
                            f"{item_index + 1:02d}"
                        )
                        document_number = (
                            f"DEMO-MERIDIAN-{kind.upper()}-"
                            f"{month_start:%Y%m}-{item_index + 1:02d}"
                        )
                        fp = fingerprint(
                            kind, record_date, amount, currency,
                            category, counterparty, document_number,
                        )
                        exists = db.query(FinancialRecord.id).filter(
                            FinancialRecord.owner_id == user.id,
                            FinancialRecord.record_type == kind,
                            FinancialRecord.duplicate_fingerprint == fp,
                        ).first()
                        if exists:
                            continue
                        db.add(FinancialRecord(
                            owner_id=user.id,
                            record_type=kind,
                            record_date=record_date,
                            amount=amount,
                            currency=currency,
                            category=category,
                            counterparty=counterparty,
                            description=f"{MARKER} demonstration {kind} record",
                            payment_method="Bank Transfer",
                            document_number=document_number,
                            attachments=[],
                            duplicate_fingerprint=fp,
                        ))
                        counts["financial_records"] += 1

            # CRM customers.
            for i in range(1, 26):
                status = "active" if i % 5 else "prospect"
                if i % 10 == 0:
                    status = "inactive"
                if add_office_record(
                    db, user.id, "customers",
                    f"{MARKER} Customer {i:03d}", status,
                    {
                        "company": f"{MARKER} Business {i:03d}",
                        "email": f"demo.customer{i:03d}@example.invalid",
                        "phone": f"+38160000{i:04d}",
                        "country": "Serbia",
                        "currency": currency,
                        "total_revenue": str(Decimal(i * 1250)),
                    },
                    f"{MARKER} Synthetic dashboard demonstration record",
                ):
                    counts["customers"] += 1

            # Leads across the complete sales pipeline.
            lead_statuses = [
                "new", "contacted", "qualified", "proposal", "won", "lost",
            ]
            for i in range(1, 26):
                status = lead_statuses[(i - 1) % len(lead_statuses)]
                if add_office_record(
                    db, user.id, "leads",
                    f"{MARKER} Lead {i:03d}", status,
                    {
                        "company": f"{MARKER} Prospect {i:03d}",
                        "email": f"demo.lead{i:03d}@example.invalid",
                        "source": ["Website", "Referral", "Campaign", "Event"][i % 4],
                        "estimated_value": str(Decimal(i * 2400)),
                        "currency": currency,
                    },
                    f"{MARKER} Synthetic sales pipeline record",
                ):
                    counts["leads"] += 1

            # Operational tasks with varied states and due dates.
            task_statuses = [
                "open", "in_progress", "blocked", "completed", "cancelled",
            ]
            for i in range(1, 36):
                due = today + timedelta(days=(i % 17) - 8)
                if add_office_record(
                    db, user.id, "tasks",
                    f"{MARKER} Operations Task {i:03d}",
                    task_statuses[(i - 1) % len(task_statuses)],
                    {
                        "description": f"{MARKER} Demonstration operational task",
                        "due_date": due.isoformat(),
                        "priority": ["low", "medium", "high"][i % 3],
                        "assigned_to": user.full_name,
                    },
                    f"{MARKER} Synthetic task for dashboard demonstration",
                ):
                    counts["tasks"] += 1

            # Document Automation records; no physical files are fabricated.
            doc_statuses = ["draft", "final", "archived"]
            doc_types = ["quotation", "order", "contract", "invoice"]
            for i in range(1, 26):
                if add_office_record(
                    db, user.id, "documents",
                    f"{MARKER} Business Document {i:03d}",
                    doc_statuses[(i - 1) % len(doc_statuses)],
                    {
                        "document_type": doc_types[(i - 1) % len(doc_types)],
                        "document_number": f"DEMO-DOC-{i:04d}",
                        "currency": currency,
                        "total": str(Decimal(i * 875)),
                    },
                    f"{MARKER} Metadata-only demonstration document; no file attached",
                ):
                    counts["documents"] += 1

            # Inventory suppliers.
            suppliers = []
            for i in range(1, 16):
                name = f"{MARKER} Supplier {i:03d}"
                supplier = db.query(InventorySupplier).filter(
                    InventorySupplier.owner_id == user.id,
                    InventorySupplier.name == name,
                ).first()
                if supplier is None:
                    supplier = InventorySupplier(
                        owner_id=user.id,
                        name=name,
                        contact_person=f"Demo Contact {i:02d}",
                        email=f"demo.supplier{i:03d}@example.invalid",
                        phone=f"+38161000{i:04d}",
                        city=["Belgrade", "Novi Sad", "Nis", "Kragujevac"][i % 4],
                        country="Serbia",
                        payment_terms_days=[15, 30, 45][i % 3],
                        notes=f"{MARKER} Synthetic supplier",
                        is_active=(i % 7 != 0),
                    )
                    db.add(supplier)
                    db.flush()
                    counts["suppliers"] += 1
                suppliers.append(supplier)

            # Warehouses.
            warehouses = []
            for i in range(1, 6):
                code = f"DEMO-MERIDIAN-WH-{i:02d}"
                warehouse = db.query(InventoryWarehouse).filter(
                    InventoryWarehouse.owner_id == user.id,
                    InventoryWarehouse.code == code,
                ).first()
                if warehouse is None:
                    warehouse = InventoryWarehouse(
                        owner_id=user.id,
                        code=code,
                        name=f"{MARKER} Warehouse {i:02d}",
                        location=[
                            "Belgrade", "Novi Sad", "Nis",
                            "Kragujevac", "Subotica",
                        ][i - 1],
                        is_active=True,
                    )
                    db.add(warehouse)
                    db.flush()
                    counts["warehouses"] += 1
                warehouses.append(warehouse)

            # Products and stock balances (all quantities are whole pieces).
            products = []
            categories = [
                "Electronics", "Office Supplies", "Components",
                "Packaging", "Tools", "Accessories",
            ]
            for i in range(1, 31):
                sku = f"DEMO-MERIDIAN-SKU-{i:04d}"
                product = db.query(InventoryProduct).filter(
                    InventoryProduct.owner_id == user.id,
                    InventoryProduct.sku == sku,
                ).first()
                if product is None:
                    product = InventoryProduct(
                        owner_id=user.id,
                        sku=sku,
                        name=f"{MARKER} Product {i:03d}",
                        category=categories[(i - 1) % len(categories)],
                        description=f"{MARKER} Synthetic inventory product",
                        unit="pcs",
                        unit_cost=Decimal(125 + i * 37),
                        reorder_level=Decimal(12 + (i % 8) * 3),
                        is_active=(i % 13 != 0),
                    )
                    db.add(product)
                    db.flush()
                    counts["products"] += 1
                products.append(product)

            for product_index, product in enumerate(products, start=1):
                for warehouse_index, warehouse in enumerate(warehouses, start=1):
                    exists = db.query(InventoryStockBalance.id).filter(
                        InventoryStockBalance.owner_id == user.id,
                        InventoryStockBalance.product_id == product.id,
                        InventoryStockBalance.warehouse_id == warehouse.id,
                    ).first()
                    if exists:
                        continue
                    quantity = 4 + ((product_index * 7 + warehouse_index * 11) % 75)
                    db.add(InventoryStockBalance(
                        owner_id=user.id,
                        product_id=product.id,
                        warehouse_id=warehouse.id,
                        quantity=quantity,
                    ))
                    counts["stock_balances"] += 1

            db.flush()
            print(f"User: {user.id} ({user.email})")
            print(f"Base currency: {currency}")
            print("New records:")
            for name, count in counts.items():
                print(f"  {name}: {count}")
            print(f"TOTAL NEW RECORDS: {sum(counts.values())}")


def main():
    parser = argparse.ArgumentParser(
        description="Seed marked MERIDIAN demo data for an existing user."
    )
    parser.add_argument(
        "--user-id", type=int, required=True,
        help="Existing active MERIDIAN user ID; no user is created.",
    )
    args = parser.parse_args()
    seed(args.user_id)


if __name__ == "__main__":
    main()
