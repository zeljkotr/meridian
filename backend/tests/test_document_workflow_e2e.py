import hashlib
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.main import app
from app.database import get_db, engine
from app.api.deps import get_current_user, get_current_admin
from app.config import settings
from app.models import Base, User, Invoice, InvoiceAuditEvent
from app.models.company_profile import CompanyProfile
from app.models.currency import CurrencySettings
from app.models.accounting_period import AccountingPeriod, AccountingPeriodAudit
from app.models.financial_record import (
    FinancialRecord,
    FinancialRecordAuditEvent,
)


PDF = b"%PDF-1.4\nOffice Suite document workflow integration test\n%%EOF"


@pytest.fixture
def workflow():
    assert engine.dialect.name == "postgresql", (
        f"PostgreSQL is mandatory; detected: {engine.dialect.name}"
    )

    connection = engine.connect()
    outer_transaction = connection.begin()

    # Temporary PostgreSQL DDL inside the test transaction.
    # PostgreSQL rolls these tables back with the outer transaction.
    Base.metadata.create_all(
        bind=connection,
        tables=[
            AccountingPeriod.__table__,
            AccountingPeriodAudit.__table__,
            CompanyProfile.__table__,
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

    try:
        admin = User(
            email="workflow-test@example.invalid",
            full_name="Workflow Test Admin",
            hashed_password="not-a-real-password",
            is_active=True,
            is_superuser=True,
            role="admin",
        )
        db.add(admin)
        db.commit()
        db.refresh(admin)

        def override_db():
            session = TestingSession()
            try:
                yield session
            finally:
                session.close()

        app.dependency_overrides[get_db] = override_db
        app.dependency_overrides[get_current_user] = lambda: admin
        app.dependency_overrides[get_current_admin] = lambda: admin

        client = TestClient(app, raise_server_exceptions=True)
        yield client, admin, TestingSession
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(original_overrides)
        db.close()

        if outer_transaction.is_active:
            outer_transaction.rollback()

        connection.close()


def test_complete_document_workflow(workflow, tmp_path, monkeypatch):
    client, admin, TestingSession = workflow
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))

    import app.api.invoices as invoice_api

    def fake_process(file_bytes, filename, db, user):
        return {
            "fingerprint": hashlib.sha256(file_bytes).hexdigest(),
            "ocr_text": (
                "SUPPLIER: Workflow Test Supplier\n"
                "INVOICE: INV-E2E-001\n"
                "DATE: 2026-11-23\nTOTAL: 120.00 EUR"
            ),
            "extracted_data": {
                "supplier_name": "Workflow Test Supplier",
                "supplier_address": "Test Street 1",
                "invoice_number": "INV-E2E-001",
                "supplier_tax_id": "TEST123",
                "supplier_email": "supplier@example.invalid",
                "invoice_date": "2026-11-23",
                "due_date": "2026-12-23",
                "currency": "EUR",
                "subtotal": "100.00",
                "tax_rate": "20.00",
                "tax_amount": "20.00",
                "total_amount": "120.00",
                "line_items": [],
                "extraction_method": "integration-test",
            },
            "validation": {
                "valid": True,
                "errors": [],
                "warnings": [],
                "requires_human_review": True,
                "calculated_total": "120.00",
            },
            "requires_human_review": True,
        }

    monkeypatch.setattr(invoice_api, "process_invoice", fake_process)

    # 1. Upload dokumenta.
    response = client.post(
        "/api/invoices/upload",
        data={"direction": "incoming"},
        files={"file": ("workflow-invoice.pdf", PDF, "application/pdf")},
    )
    assert response.status_code == 201, response.text
    invoice_id = response.json()["invoice"]["id"]
    assert response.json()["invoice"]["status"] == "pending_review"

    # 2. Provera OCR ekstrakcije i pregleda.
    response = client.get(f"/api/invoices/{invoice_id}/review")
    assert response.status_code == 200, response.text
    review = response.json()
    assert review["status"] == "pending_review"
    assert review["extraction"]["invoice_number"] == "INV-E2E-001"
    assert review["ocr_text"]
    assert review["requires_human_review"] is True

    # 3. Duplikat istog dokumenta mora biti odbijen.
    response = client.post(
        "/api/invoices/upload",
        data={"direction": "incoming"},
        files={"file": ("duplicate.pdf", PDF, "application/pdf")},
    )
    assert response.status_code == 409, response.text

    # 4. Odobravanje fakture.
    response = client.post(f"/api/invoices/{invoice_id}/approve")
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "approved"

    # 5. Preuzimanje originalnog dokumenta.
    response = client.get(f"/api/invoices/{invoice_id}/download")
    assert response.status_code == 200, response.text
    assert response.content == PDF

    # 6. Audit trag uploadovanja i odobravanja.
    response = client.get(f"/api/invoices/{invoice_id}/audit")
    assert response.status_code == 200, response.text
    events = response.json()
    event_types = {event["event_type"] for event in events}
    assert "uploaded" in event_types
    assert "approved" in event_types

    # 7. Kreiranje finansijskog zapisa povezanog sa fakturom.
    response = client.post(
        "/api/financial-records",
        json={
            "record_type": "expense",
            "record_date": "2026-11-23",
            "amount": "120.00",
            "currency": "EUR",
            "category": "Office supplies",
            "counterparty": "Workflow Test Supplier",
            "description": "Linked invoice integration test",
            "payment_method": "bank_transfer",
            "document_number": "INV-E2E-001",
            "invoice_id": invoice_id,
        },
    )
    assert response.status_code == 201, response.text
    record_id = response.json()["id"]
    assert response.json()["invoice_id"] == invoice_id

    # 8. Provera da finansijski zapis zaista čuva vezu sa fakturom.
    response = client.get(f"/api/financial-records/{record_id}")
    assert response.status_code == 200, response.text
    assert response.json()["invoice_id"] == invoice_id
    assert response.json()["amount"] == "120.00"

    # 9. Provera da faktura i dalje postoji i da je odobrena.
    response = client.get(f"/api/invoices/{invoice_id}")
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "approved"
    assert response.json()["invoice_number"] == "INV-E2E-001"


def test_document_automation_full_lifecycle(workflow, tmp_path, monkeypatch):
    client, admin, TestingSession = workflow
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    with TestingSession() as db:
        db.add(CurrencySettings(owner_id=admin.id, base_currency="EUR"))
        db.commit()

    import app.api.office as office_api

    test_pdf = b"%PDF-1.4\nMERIDIAN document lifecycle test\n%%EOF"
    monkeypatch.setattr(office_api, "_doc_pdf_bytes", lambda data: test_pdf)

    template_ids = {}
    for doc_type in ("invoice", "quotation", "order", "contract"):
        response = client.post(
            "/api/records/document_templates",
            json={
                "title": f"{doc_type.title()} Test Template",
                "status": "active",
                "data": {
                    "template_type": doc_type,
                    "page_size": "A4",
                    "html_content": (
                        "<html><body><h1>{{document_number}}</h1>"
                        "<p>{{customer_name}}</p><p>{{reference}}</p><p>{{line_items}}</p>"
                        "<p>{{total_amount}}</p></body></html>"
                    ),
                },
            },
        )
        assert response.status_code == 201, response.text
        template_ids[doc_type] = response.json()["id"]

    response = client.post(
        "/api/records/customers",
        json={
            "title": "MERIDIAN Lifecycle Test Customer",
            "status": "active",
            "data": {
                "company": "MERIDIAN Lifecycle Test Customer",
                "address": "Test Address 1",
                "email": "customer@example.invalid",
            },
        },
    )
    assert response.status_code == 201, response.text
    customer_id = response.json()["id"]

    response = client.get("/api/documents/templates")
    assert response.status_code == 200, response.text
    assert {item["data"]["template_type"] for item in response.json()} >= {
        "invoice", "quotation", "order", "contract"
    }

    response = client.post(
        "/api/documents/generate",
        json={
            "template_id": template_ids["invoice"],
            "customer_id": customer_id,
            "document_date": "2026-11-25",
            "due_date": "2026-12-25",
            "currency": "USD",  # Must not override the configured EUR base currency.
            "reference": "LIFECYCLE-001",
            "company_name": "MERIDIAN Test Company",
            "company_address": "Company Address 1",
            "line_items": [{
                "description": "Professional services",
                "quantity": "2",
                "unit_price": "100",
                "tax_rate": "20",
            }],
            "notes": "Initial draft",
        },
    )
    assert response.status_code == 201, response.text
    document = response.json()
    document_id = document["id"]
    assert document["status"] == "draft"
    assert document["data"]["document_number"].startswith("INV-2026-")

    response = client.patch(
        f"/api/documents/{document_id}",
        json={
            "notes": "Updated draft",
            "reference": "LIFECYCLE-UPDATED",
            "line_items": [{
                "description": "Updated professional services",
                "quantity": "3",
                "unit_price": "150",
                "tax_rate": "20",
            }],
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"]["notes"] == "Updated draft"
    assert response.json()["data"]["total_amount"] == "540.00"

    response = client.get(f"/api/documents/{document_id}/preview")
    assert response.status_code == 200, response.text
    assert "Updated professional services" in response.text
    assert "LIFECYCLE-UPDATED" in response.text

    response = client.get(f"/api/documents/{document_id}/history")
    assert response.status_code == 200, response.text
    assert [event["event"] for event in response.json()] == ["created", "updated"]

    response = client.post(f"/api/documents/{document_id}/finalize")
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "final"

    # Finalized invoices must be created in Finance, not merely marked final.
    document_number = document["data"]["document_number"]
    with TestingSession() as db:
        finance_invoice = db.query(Invoice).filter(
            Invoice.invoice_number == document_number
        ).one()

        assert finance_invoice.direction == "outgoing"
        assert finance_invoice.status == "pending_review"
        assert finance_invoice.payment_status == "unpaid"
        assert finance_invoice.currency == "EUR"
        assert str(finance_invoice.subtotal) == "450.00"
        assert str(finance_invoice.tax_amount) == "90.00"
        assert str(finance_invoice.total_amount) == "540.00"
        assert finance_invoice.duplicate_fingerprint == hashlib.sha256(
            test_pdf
        ).hexdigest()

        finance_events = db.query(InvoiceAuditEvent).filter(
            InvoiceAuditEvent.invoice_id == finance_invoice.id
        ).all()
        assert any(
            event.event_type == "created"
            and "Generated from finalized document" in (event.details or "")
            for event in finance_events
        )

    response = client.get(f"/api/documents/{document_id}/pdf")
    assert response.status_code == 200, response.text
    assert response.content == test_pdf

    response = client.post(f"/api/documents/{document_id}/archive")
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "archived"

    response = client.get(f"/api/documents/{document_id}/history")
    assert response.status_code == 200, response.text
    assert [event["event"] for event in response.json()] == [
        "created", "updated", "finalized", "archived"
    ]


def test_company_profile_is_embedded_in_generated_outputs(
    workflow, monkeypatch
):
    from io import BytesIO
    import re
    import zlib

    from openpyxl import load_workbook

    client, admin, TestingSession = workflow

    import app.api.office as office_api
    import app.services.business_reports as reports_service

    profile = CompanyProfile(
        id=1,
        legal_company_name="MERIDIAN Legal Entity Ltd",
        display_name="MERIDIAN Business",
        registration_tax_id="TAX-TEST-2026",
        vat_number="VAT-TEST-2026",
        business_email="office@meridian.example",
        phone_number="+381 11 123 456",
        website="https://meridian.example",
        industry="Business Software",
        street_address="Test Business Street 15",
        city="Belgrade",
        postal_code="11000",
        country="Serbia",
        logo_url="",
        brand_name="MERIDIAN Enterprise",
        document_footer_text="MERIDIAN CONFIDENTIAL FOOTER",
    )

    with TestingSession() as db:
        db.add(profile)
        db.commit()

    # Avoid external logo/network access in this output test.
    monkeypatch.setattr(
        office_api, "_doc_logo_data_uri", lambda _url: ""
    )

    rendered_pdf_paragraphs = []
    original_paragraph = office_api.Paragraph

    def capture_pdf_paragraph(content, *args, **kwargs):
        rendered_pdf_paragraphs.append(str(content))
        return original_paragraph(content, *args, **kwargs)

    monkeypatch.setattr(office_api, "Paragraph", capture_pdf_paragraph)

    expected_pdf_text = (
        "MERIDIAN Enterprise",
        "MERIDIAN Legal Entity Ltd",
        "MERIDIAN Business",
        "TAX-TEST-2026",
        "VAT-TEST-2026",
        "office@meridian.example",
        "+381 11 123 456",
        "Business Software",
        "Test Business Street 15",
        "Belgrade",
        "11000",
        "Serbia",
        "MERIDIAN CONFIDENTIAL FOOTER",
    )

    with TestingSession() as db:
        saved_profile = db.query(CompanyProfile).filter(
            CompanyProfile.id == 1
        ).one()
        snapshot = office_api._doc_profile_snapshot(saved_profile)

    # HTML Preview branding.
    html_values = office_api._doc_html_brand_values(snapshot)
    rendered_html = office_api._doc_render_html(
        "<html><body>{{document_number}}</body></html>",
        {
            **html_values,
            "document_number": "DOC-BRAND-001",
            "currency": "EUR",
        },
        [],
    )

    for value in (
        "MERIDIAN Enterprise",
        "MERIDIAN Legal Entity Ltd",
        "MERIDIAN Business",
        "TAX-TEST-2026",
        "VAT-TEST-2026",
        "office@meridian.example",
        "MERIDIAN CONFIDENTIAL FOOTER",
    ):
        assert value in rendered_html

    # Actual Document Automation PDF generation.
    document_data = {
        **snapshot,
        "document_type": "invoice",
        "document_number": "DOC-BRAND-001",
        "document_date": "2026-11-27",
        "due_date": "2026-12-27",
        "company_name": snapshot["display_name"],
        "company_address": office_api._doc_company_address(saved_profile),
        "customer_name": "Test Customer",
        "customer_address": "Customer Street 1",
        "customer_email": "customer@example.invalid",
        "currency": "EUR",
        "line_items": [],
        "subtotal": "100.00",
        "tax_amount": "20.00",
        "total_amount": "120.00",
        "notes": "",
        "page_size": "A4",
    }

    document_pdf = office_api._doc_pdf_bytes(document_data)
    assert document_pdf.startswith(b"%PDF")
    document_pdf_text = " ".join(rendered_pdf_paragraphs)

    for value in expected_pdf_text:
        assert value in document_pdf_text, (
            f"Document PDF is missing Company Profile value: {value!r}"
        )

    # Business Reports PDF and XLSX use the same saved Company Profile.
    monkeypatch.setattr(
        reports_service,
        "build_business_report",
        lambda **_kwargs: {
            "current": {},
            "previous": {},
            "position": {},
        },
    )

    import reportlab.platypus as reportlab_platypus

    report_rendered_paragraphs = []
    original_report_paragraph = reportlab_platypus.Paragraph

    def capture_report_paragraph(content, *args, **kwargs):
        report_rendered_paragraphs.append(str(content))
        return original_report_paragraph(content, *args, **kwargs)

    monkeypatch.setattr(
        reportlab_platypus, "Paragraph", capture_report_paragraph
    )

    response = client.get("/api/reports/business/export?format=pdf")
    assert response.status_code == 200, response.text
    assert response.content.startswith(b"%PDF")

    report_pdf_text = " ".join(report_rendered_paragraphs)
    for value in expected_pdf_text:
        assert value in report_pdf_text, (
            f"Business Reports PDF is missing Company Profile value: {value!r}"
        )

    response = client.get("/api/reports/business/export?format=xlsx")
    assert response.status_code == 200, response.text

    workbook = load_workbook(BytesIO(response.content), data_only=True)
    sheet = workbook["Business Reports"]
    xlsx_text = "\n".join(
        str(cell.value)
        for row in sheet.iter_rows()
        for cell in row
        if cell.value is not None
    )

    for value in (
        "MERIDIAN Enterprise",
        "MERIDIAN Business",
        "MERIDIAN Legal Entity Ltd",
        "TAX-TEST-2026",
        "VAT-TEST-2026",
        "office@meridian.example",
        "+381 11 123 456",
        "Business Software",
        "MERIDIAN CONFIDENTIAL FOOTER",
    ):
        assert value in xlsx_text, (
            f"Business Reports XLSX is missing Company Profile value: {value}"
        )

    workbook.close()
