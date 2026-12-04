import json
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.main import app
from app.database import get_db, engine
from app.api.deps import get_current_user
from app.models import Base, User, Invoice
from app.models.office_record import OfficeRecord
from app.models.currency import CurrencySettings
from app.models.invoice import (
    InvoicePayment,
    InvoiceRefund,
    InvoiceCreditNote,
)


@pytest.fixture
def customer_test_env():
    assert engine.dialect.name == "postgresql", (
        f"PostgreSQL is mandatory; detected: {engine.dialect.name}"
    )

    connection = engine.connect()
    outer_transaction = connection.begin()

    Base.metadata.create_all(
        bind=connection,
        tables=[
            OfficeRecord.__table__,
            CurrencySettings.__table__,
            Invoice.__table__,
            InvoicePayment.__table__,
            InvoiceRefund.__table__,
            InvoiceCreditNote.__table__,
        ],
        checkfirst=True,
    )

    TestingSession = sessionmaker(
        bind=connection,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )

    db = TestingSession()
    original_overrides = app.dependency_overrides.copy()
    current_user = {}

    try:
        admin = User(
            email="customers-admin@example.invalid",
            full_name="Customers Test Admin",
            hashed_password="not-a-real-password",
            is_active=True,
            is_superuser=True,
            role="admin",
        )
        other_user = User(
            email="customers-user@example.invalid",
            full_name="Customers Test User",
            hashed_password="not-a-real-password",
            is_active=True,
            is_superuser=False,
            role="user",
        )
        db.add_all([admin, other_user])
        db.commit()
        db.refresh(admin)
        db.refresh(other_user)
        db.add_all([
            CurrencySettings(owner_id=admin.id, base_currency="EUR"),
            CurrencySettings(owner_id=other_user.id, base_currency="EUR"),
        ])
        db.commit()

        current_user["value"] = admin

        def override_db():
            session = TestingSession()
            try:
                yield session
            finally:
                session.close()

        app.dependency_overrides[get_db] = override_db
        app.dependency_overrides[get_current_user] = (
            lambda: current_user["value"]
        )

        client = TestClient(app, raise_server_exceptions=True)
        yield client, admin, other_user, current_user, TestingSession
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(original_overrides)
        db.close()

        if outer_transaction.is_active:
            outer_transaction.rollback()

        connection.close()


def create_customer(client, title, **overrides):
    payload = {
        "title": title,
        "status": "active",
        "data": {
            "company": title,
            "email": f"{title.lower().replace(' ', '.')}@example.invalid",
            "tax_id": "",
            "contact": "Test Contact",
            "currency": "EUR",
        },
        "notes": "Customer integration test",
    }
    payload.update(overrides)
    response = client.post("/api/customers", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def test_customer_create_update_and_duplicate_protection(customer_test_env):
    client, _, _, _, _ = customer_test_env

    customer = create_customer(client, "Acme Test Ltd")
    customer_id = customer["id"]

    assert customer["title"] == "Acme Test Ltd"
    assert customer["data"]["company"] == "Acme Test Ltd"

    duplicate = client.post(
        "/api/customers",
        json={
            "title": "ACME TEST LTD",
            "data": {"company": "Another Company"},
        },
    )
    assert duplicate.status_code == 409

    updated = client.patch(
        f"/api/customers/{customer_id}",
        json={"data": {"phone": "+38160000000"}},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["data"]["phone"] == "+38160000000"
    assert updated.json()["data"]["email"] == customer["data"]["email"]
    assert updated.json()["data"]["company"] == "Acme Test Ltd"

    renamed = client.patch(
        f"/api/customers/{customer_id}",
        json={"title": "Acme Renamed Ltd"},
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["title"] == "Acme Renamed Ltd"
    assert renamed.json()["data"]["company"] == "Acme Renamed Ltd"

    custom = create_customer(
        client,
        "Custom Company Contact",
        data={"company": "Distinct Legal Entity", "email": "custom@example.invalid"},
    )
    custom_renamed = client.patch(
        f"/api/customers/{custom['id']}",
        json={"title": "Custom Contact Renamed"},
    )
    assert custom_renamed.status_code == 200, custom_renamed.text
    assert custom_renamed.json()["data"]["company"] == "Distinct Legal Entity"


def test_customer_search_status_filter_and_pagination(customer_test_env):
    client, _, other_user, current_user, _ = customer_test_env
    current_user["value"] = other_user

    create_customer(client, "Alpha Customer")
    create_customer(
        client,
        "Beta Customer",
        status="prospect",
        data={"company": "Beta Customer", "city": "Nis"},
    )
    create_customer(client, "Gamma Customer")

    response = client.get("/api/customers?q=beta&status=prospect")
    assert response.status_code == 200, response.text
    result = response.json()

    assert result["total"] == 1
    assert result["items"][0]["title"] == "Beta Customer"

    page = client.get("/api/customers?page=1&page_size=2")
    assert page.status_code == 200, page.text
    assert page.json()["total"] == 3
    assert len(page.json()["items"]) == 2
    assert page.json()["page"] == 1


def test_customer_owner_isolation(customer_test_env):
    client, admin, other_user, current_user, TestingSession = customer_test_env

    create_customer(client, "Admin Owned Customer")

    db = TestingSession()
    try:
        db.add(
            OfficeRecord(
                kind="customers",
                title="Other User Customer",
                status="active",
                data={"company": "Other User Customer"},
                owner_id=other_user.id,
            )
        )
        db.commit()
    finally:
        db.close()

    current_user["value"] = other_user
    response = client.get("/api/customers")

    assert response.status_code == 200, response.text
    titles = {item["title"] for item in response.json()["items"]}
    assert titles == {"Other User Customer"}

    hidden = client.get("/api/customers/1")
    assert hidden.status_code == 404


def test_customer_profile_calculates_invoice_financials(customer_test_env):
    client, admin, _, _, TestingSession = customer_test_env

    customer = create_customer(client, "Financial Test Ltd")
    customer_id = customer["id"]

    db = TestingSession()
    try:
        invoice = Invoice(
            invoice_number="CUST-TEST-001",
            direction="outgoing",
            invoice_date=date(2026, 10, 1),
            due_date=date(2020, 1, 1),
            currency="EUR",
            subtotal=Decimal("100.00"),
            tax_amount=Decimal("20.00"),
            total_amount=Decimal("120.00"),
            status="approved",
            payment_status="partial",
            original_filename="customer-test.pdf",
            stored_filename="customer-test-unique.pdf",
            file_path="/tmp/customer-test.pdf",
            extraction_data=json.dumps({
                "customer_name": "Financial Test Ltd",
            }),
            duplicate_fingerprint="a" * 64,
            uploaded_by=admin.id,
        )
        db.add(invoice)
        db.commit()
        db.refresh(invoice)

        db.add_all([
            InvoicePayment(
                invoice_id=invoice.id,
                amount=Decimal("40.00"),
                currency="EUR",
                created_by=admin.id,
            ),
            InvoiceRefund(
                invoice_id=invoice.id,
                amount=Decimal("10.00"),
                currency="EUR",
                created_by=admin.id,
            ),
            InvoiceCreditNote(
                invoice_id=invoice.id,
                amount=Decimal("5.00"),
                currency="EUR",
                reason="Test credit",
                created_by=admin.id,
            ),
            OfficeRecord(
                kind="documents",
                title="Customer Linked Document",
                status="final",
                data={"customer_id": str(customer_id)},
                owner_id=admin.id,
            ),
        ])
        db.commit()
    finally:
        db.close()

    response = client.get(f"/api/customers/{customer_id}")
    assert response.status_code == 200, response.text

    profile = response.json()
    summary = profile["financial_summary"]

    assert summary["revenue"]["EUR"] == "115.00"
    assert summary["collected"]["EUR"] == "30.00"
    assert summary["outstanding"]["EUR"] == "85.00"
    assert summary["overdue_invoice_count"] == 1
    assert summary["invoice_count"] == 1
    assert len(profile["invoices"]) == 1
    assert len(profile["documents"]) == 1
    assert profile["documents"][0]["title"] == "Customer Linked Document"


def test_customer_with_linked_records_cannot_be_deleted(customer_test_env):
    client, admin, _, _, TestingSession = customer_test_env

    customer = create_customer(client, "Protected Customer")

    db = TestingSession()
    try:
        db.add(
            OfficeRecord(
                kind="documents",
                title="Linked Customer Document",
                status="draft",
                data={"customer_id": str(customer["id"])},
                owner_id=admin.id,
            )
        )
        db.commit()
    finally:
        db.close()

    response = client.delete(f"/api/customers/{customer['id']}")
    assert response.status_code == 409

    profile = client.get(f"/api/customers/{customer['id']}")
    assert profile.status_code == 200
