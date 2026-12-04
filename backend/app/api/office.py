from sqlalchemy import literal_column
import shutil
import hashlib
import re
import io
import html
import base64
import ipaddress
import socket
import urllib.request
from urllib.parse import urlsplit
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
import os
import time

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import String, cast, func, or_, text
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.config import settings
from app.database import get_db
from app.models.financial_record import FinancialRecord, FinancialRecordPayment
from app.models.invoice import Invoice, InvoiceAuditEvent
from app.models.invoice import InvoicePayment
from app.models.office_record import OfficeRecord
from app.models.company_profile import CompanyProfile
from app.models.user import User
from app.schemas.customer import CustomerCreate, CustomerUpdate
from app.services.customer_service import customer_dashboard, customer_profile
from app.services.currency import get_base_currency

router = APIRouter()
KINDS = {"customers", "tasks", "leads", "documents", "document_templates", "emails"}
ALLOWED_STATUS = {
    "customers": {"active", "inactive", "prospect"},
    "tasks": {"open", "in_progress", "blocked", "completed", "cancelled"},
    "leads": {"new", "contacted", "qualified", "proposal", "won", "lost"},
    "documents": {"draft", "final", "archived"},
    "document_templates": {"draft", "active", "archived"},
    "emails": {"draft", "queued", "sent", "received", "archived"},
}


class RecordCreate(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    status: str = Field(default="active", min_length=1, max_length=40)
    data: dict = Field(default_factory=dict)
    notes: str | None = Field(default=None, max_length=20000)


class RecordUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    status: str | None = Field(default=None, min_length=1, max_length=40)
    data: dict | None = None
    notes: str | None = Field(default=None, max_length=20000)


def record_dict(item: OfficeRecord) -> dict:
    return {
        "id": item.id,
        "kind": item.kind,
        "title": item.title,
        "status": item.status,
        "data": item.data or {},
        "notes": item.notes,
        "owner_id": item.owner_id,
        "created_at": item.created_at,
        "updated_at": item.updated_at,
    }


def check_kind(kind: str):
    if kind not in KINDS:
        raise HTTPException(status_code=404, detail="Office module not found.")


def visible_records(db: Session, kind: str, user: User):
    query = db.query(OfficeRecord).filter(OfficeRecord.kind == kind)
    if not user.is_superuser:
        query = query.filter(OfficeRecord.owner_id == user.id)
    return query


@router.get("/records/{kind}")
def list_records(
    kind: str,
    q: str | None = Query(default=None, max_length=200),
    record_status: str | None = Query(default=None, alias="status", max_length=40),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    check_kind(kind)
    query = visible_records(db, kind, user)
    if q:
        query = query.filter(OfficeRecord.title.ilike(f"%{q.strip()}%"))
    if record_status:
        query = query.filter(OfficeRecord.status == record_status)
    total = query.count()
    items = query.order_by(OfficeRecord.updated_at.desc()).offset((page - 1) * page_size).limit(page_size).all()
    return {"items": [record_dict(x) for x in items], "total": total, "page": page, "page_size": page_size}


@router.post("/records/{kind}", status_code=status.HTTP_201_CREATED)
def create_record(
    kind: str,
    payload: RecordCreate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    check_kind(kind)
    if payload.status not in ALLOWED_STATUS[kind]:
        raise HTTPException(status_code=422, detail="Unsupported status for this module.")
    item = OfficeRecord(
        kind=kind,
        title=payload.title.strip(),
        status=payload.status,
        data=payload.data,
        notes=payload.notes,
        owner_id=user.id,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return record_dict(item)


@router.get("/records/{kind}/{record_id}")
def get_record(
    kind: str,
    record_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    check_kind(kind)
    item = visible_records(db, kind, user).filter(OfficeRecord.id == record_id).first()
    if item is None:
        raise HTTPException(status_code=404, detail="Record not found.")
    return record_dict(item)


@router.patch("/records/{kind}/{record_id}")
def update_record(
    kind: str,
    record_id: int,
    payload: RecordUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    check_kind(kind)
    item = visible_records(db, kind, user).filter(OfficeRecord.id == record_id).first()
    if item is None:
        raise HTTPException(status_code=404, detail="Record not found.")
    changes = payload.model_dump(exclude_unset=True)
    if kind == "documents" and item.status == "final":
        raise HTTPException(status_code=409, detail="Finalized documents are immutable.")
    if kind == "documents" and item.data and item.data.get("document_number") and "status" in changes:
        raise HTTPException(status_code=409, detail="Use the document lifecycle actions to change document status.")
    if "status" in changes and changes["status"] not in ALLOWED_STATUS[kind]:
        raise HTTPException(status_code=422, detail="Unsupported status for this module.")
    if "title" in changes and changes["title"] is not None:
        changes["title"] = changes["title"].strip()
    for key, value in changes.items():
        setattr(item, key, value)
    db.commit()
    db.refresh(item)
    return record_dict(item)


@router.delete("/records/{kind}/{record_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_record(
    kind: str,
    record_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    check_kind(kind)
    item = visible_records(db, kind, user).filter(OfficeRecord.id == record_id).first()
    if item is None:
        raise HTTPException(status_code=404, detail="Record not found.")
    if kind == "documents" and item.status != "draft":
        raise HTTPException(status_code=409, detail="Only draft documents can be deleted.")
    if kind == "document_templates":
        used = visible_records(db, "documents", user).filter(
            OfficeRecord.data["template_id"].as_string() == str(record_id)
        ).first()
        if used:
            raise HTTPException(status_code=409, detail="This template is used by existing documents and cannot be deleted.")
    db.delete(item)
    db.commit()




def _customer_visible(db: Session, customer_id: int, user: User):
    item = visible_records(db, "customers", user).filter(
        OfficeRecord.id == customer_id
    ).first()
    if item is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    return item


def _check_customer_duplicate(db, user, title, data, exclude_id=None):
    title_key = (title or "").strip().casefold()
    tax_id = str(data.get("tax_id") or "").strip().casefold()
    email = str(data.get("email") or "").strip().casefold()
    company = str(data.get("company") or "").strip().casefold()

    query = visible_records(db, "customers", user)
    if exclude_id is not None:
        query = query.filter(OfficeRecord.id != exclude_id)

    for item in query.all():
        current = item.data or {}
        if title_key and item.title.strip().casefold() == title_key:
            raise HTTPException(status_code=409, detail="A customer with this name already exists.")
        if company and str(current.get("company") or "").strip().casefold() == company:
            raise HTTPException(status_code=409, detail="A customer with this company name already exists.")
        if tax_id and str(current.get("tax_id") or "").strip().casefold() == tax_id:
            raise HTTPException(status_code=409, detail="A customer with this Tax ID already exists.")
        if email and str(current.get("email") or "").strip().casefold() == email:
            raise HTTPException(status_code=409, detail="A customer with this email already exists.")


def _customer_payload_data(data):
    result = dict(data or {})
    result.setdefault("company", "")
    result.setdefault("contact", "")
    result.setdefault("email", "")
    result.setdefault("phone", "")
    result.setdefault("website", "")
    return result


@router.get("/customers/dashboard")
def customers_dashboard(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return customer_dashboard(db, user)


@router.get("/customers")
def list_customers(
    q: str | None = Query(default=None, max_length=200),
    customer_status: str | None = Query(default=None, alias="status", pattern="^(active|inactive|prospect)$"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=200),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    query = visible_records(db, "customers", user)
    if customer_status:
        query = query.filter(OfficeRecord.status == customer_status)

    # Search all customer fields before pagination so totals and pages are accurate.
    items = query.order_by(
        OfficeRecord.updated_at.desc(), OfficeRecord.id.desc()
    ).all()
    if q and q.strip():
        term = q.strip().casefold()
        items = [
            item for item in items
            if term in item.title.casefold()
            or term in (item.notes or "").casefold()
            or any(term in str(value).casefold()
                   for value in (item.data or {}).values())
        ]

    total = len(items)
    offset = (page - 1) * page_size
    selected = items[offset:offset + page_size]
    return {
        "items": [record_dict(item) for item in selected],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.post("/customers", status_code=status.HTTP_201_CREATED)
def create_customer(
    payload: CustomerCreate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    title = payload.title.strip()
    if not title:
        raise HTTPException(status_code=422, detail="Customer name is required.")

    data = _customer_payload_data(payload.data.model_dump())
    if not data.get("company"):
        data["company"] = title

    _check_customer_duplicate(db, user, title, data)

    item = OfficeRecord(
        kind="customers",
        title=title,
        status=payload.status,
        data=data,
        notes=payload.notes,
        owner_id=user.id,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return record_dict(item)


@router.get("/customers/{customer_id}")
def get_customer(
    customer_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    customer = _customer_visible(db, customer_id, user)
    return customer_profile(db, customer, user)


@router.patch("/customers/{customer_id}")
def update_customer(
    customer_id: int,
    payload: CustomerUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    customer = _customer_visible(db, customer_id, user)
    changes = payload.model_dump(exclude_unset=True)
    if "title" in changes and changes["title"] is not None:
        changes["title"] = changes["title"].strip()
        if not changes["title"]:
            raise HTTPException(status_code=422, detail="Customer name is required.")

    original_company = str((customer.data or {}).get("company") or "").strip()
    merged_data = dict(customer.data or {})
    incoming_data = changes.get("data") if isinstance(changes.get("data"), dict) else {}
    if incoming_data:
        merged_data.update(incoming_data)
        merged_data = _customer_payload_data(merged_data)

    effective_title = changes.get("title") or customer.title
    if (
        "title" in changes
        and original_company.casefold() == customer.title.strip().casefold()
        and "company" not in incoming_data
    ):
        merged_data["company"] = effective_title
    elif not str(merged_data.get("company") or "").strip():
        merged_data["company"] = effective_title
    _check_customer_duplicate(
        db, user, effective_title, merged_data, exclude_id=customer.id
    )
    if "data" in changes or "title" in changes:
        changes["data"] = merged_data

    for key, value in changes.items():
        setattr(customer, key, value)
    db.commit()
    db.refresh(customer)
    return record_dict(customer)


@router.delete("/customers/{customer_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_customer(
    customer_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    customer = _customer_visible(db, customer_id, user)
    profile = customer_profile(db, customer, user)
    if profile["documents"] or profile["invoices"] or profile["transactions"]:
        raise HTTPException(
            status_code=409,
            detail="This customer has linked documents or financial records. Deactivate the customer instead.",
        )
    db.delete(customer)
    db.commit()


@router.get("/reports/summary")
def reports_summary(
    start_date: date | None = None,
    end_date: date | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    invoice_query = db.query(Invoice)
    if not user.is_superuser:
        invoice_query = invoice_query.filter(Invoice.uploaded_by == user.id)

    invoice_count = invoice_query.count()

    try:
        pending_review = invoice_query.filter(
            Invoice.status.in_(["pending_review", "needs_review"])
        ).count()
    except Exception:
        pending_review = 0

    amount_rows = invoice_query.with_entities(
        Invoice.currency,
        func.sum(Invoice.total_amount),
    ).group_by(Invoice.currency).all()

    payment_totals = (
        db.query(
            InvoicePayment.invoice_id.label("invoice_id"),
            func.coalesce(func.sum(InvoicePayment.amount), 0).label("paid_amount"),
        )
        .group_by(InvoicePayment.invoice_id)
        .subquery()
    )

    paid_rows = (
        invoice_query
        .outerjoin(
            payment_totals,
            payment_totals.c.invoice_id == Invoice.id,
        )
        .with_entities(
            Invoice.currency,
            func.coalesce(func.sum(payment_totals.c.paid_amount), 0),
        )
        .group_by(Invoice.currency)
        .all()
    )

    record_query = db.query(FinancialRecord)
    if not user.is_superuser:
        record_query = record_query.filter(FinancialRecord.owner_id == user.id)
    if start_date:
        record_query = record_query.filter(FinancialRecord.record_date >= start_date)
    if end_date:
        record_query = record_query.filter(FinancialRecord.record_date <= end_date)

    income_rows = record_query.filter(
        FinancialRecord.record_type == "income"
    ).with_entities(
        FinancialRecord.currency,
        func.sum(FinancialRecord.amount),
    ).group_by(FinancialRecord.currency).all()

    expense_rows = record_query.filter(
        FinancialRecord.record_type == "expense"
    ).with_entities(
        FinancialRecord.currency,
        func.sum(FinancialRecord.amount),
    ).group_by(FinancialRecord.currency).all()

    category_rows = record_query.with_entities(
        FinancialRecord.record_type,
        FinancialRecord.currency,
        FinancialRecord.category,
        func.sum(FinancialRecord.amount),
        func.count(FinancialRecord.id),
    ).group_by(
        FinancialRecord.record_type,
        FinancialRecord.currency,
        FinancialRecord.category,
    ).order_by(
        FinancialRecord.record_type,
        FinancialRecord.currency,
        FinancialRecord.category,
    ).all()

    payment_query = db.query(FinancialRecordPayment).join(
        FinancialRecord,
        FinancialRecordPayment.record_id == FinancialRecord.id,
    )
    if not user.is_superuser:
        payment_query = payment_query.filter(FinancialRecord.owner_id == user.id)
    if start_date:
        payment_query = payment_query.filter(FinancialRecordPayment.payment_date >= start_date)
    if end_date:
        payment_query = payment_query.filter(FinancialRecordPayment.payment_date <= end_date)

    payment_rows = payment_query.with_entities(
        FinancialRecord.currency,
        func.sum(FinancialRecordPayment.amount),
    ).group_by(FinancialRecord.currency).all()

    financial_income = {c: str(v or 0) for c, v in income_rows}
    financial_expense = {c: str(v or 0) for c, v in expense_rows}
    financial_currencies = sorted(set(financial_income) | set(financial_expense))
    financial_net = {
        currency: str(
            __import__("decimal").Decimal(financial_income.get(currency, "0"))
            - __import__("decimal").Decimal(financial_expense.get(currency, "0"))
        )
        for currency in financial_currencies
    }

    return {
        "generated_on": date.today().isoformat(),
        "period": {
            "start_date": start_date.isoformat() if start_date else None,
            "end_date": end_date.isoformat() if end_date else None,
        },
        "invoices": {
            "count": invoice_count,
            "pending_review": pending_review,
            "amounts_by_currency": {c: str(v or 0) for c, v in amount_rows},
            "paid_amounts_by_currency": {c: str(v or 0) for c, v in paid_rows},
        },
        "financial": {
            "income_by_currency": financial_income,
            "expense_by_currency": financial_expense,
            "net_by_currency": financial_net,
            "payments_by_currency": {c: str(v or 0) for c, v in payment_rows},
            "by_category": [
                {
                    "record_type": record_type,
                    "currency": currency,
                    "category": category,
                    "amount": str(amount or 0),
                    "records": int(records or 0),
                }
                for record_type, currency, category, amount, records in category_rows
            ],
        },
        "records": {
            "financial_records": record_query.count(),
        },
    }




def _read_system_monitoring_metrics(response_started: float) -> dict:
    from app.services.monitoring import read_system_metrics

    return read_system_metrics(response_started)


@router.get("/monitoring/status")
def monitoring_status(
    response_started: float = Depends(lambda: time.perf_counter()),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    checks = {}
    try:
        db.execute(text("SELECT 1"))
        checks["database"] = {"status": "healthy"}
    except Exception:
        checks["database"] = {"status": "error"}

    upload_path = Path(settings.upload_dir)
    try:
        upload_path.mkdir(parents=True, exist_ok=True)
        usage = shutil.disk_usage(upload_path)
        checks["file_storage"] = {
            "status": "healthy" if upload_path.is_dir() and upload_path.stat().st_mode else "warning",
            "path": str(upload_path),
            "free_bytes": usage.free,
            "total_bytes": usage.total,
        }
    except OSError:
        checks["file_storage"] = {"status": "error"}

    checks["email_integration"] = {
        "status": "not_configured",
        "detail": "Connect an email provider before inbox synchronization or sending.",
    }
    checks["ai_integration"] = {
        "status": "not_configured",
        "detail": "Configure an AI provider to enable AI-assisted processing.",
    }
    checks["automation"] = {
        "status": "not_configured",
        "detail": "Configure an automation service to enable workflow execution.",
    }

    overall = "healthy" if all(
        item["status"] == "healthy" for key, item in checks.items()
        if key in {"database", "file_storage"}
    ) else "degraded"

    from app.services.monitoring import evaluate_alerts, ALERT_THRESHOLDS

    system_metrics = _read_system_monitoring_metrics(response_started)

    return {
        "status": overall,
        "checks": checks,
        "system_metrics": system_metrics,
        "active_alerts": evaluate_alerts(system_metrics),
        "alert_thresholds": ALERT_THRESHOLDS,
    }


@router.get("/monitoring/history")
def monitoring_history(
    period: str = Query("1h", pattern="^(1h|6h|24h|7d)$"),
    user: User = Depends(get_current_user),
):
    from app.services.monitoring import (
        read_history,
        evaluate_alerts,
        ALERT_THRESHOLDS,
    )

    samples = read_history(period)
    latest_metrics = samples[-1].get("system_metrics", {}) if samples else {}

    return {
        "period": period,
        "samples": samples,
        "active_alerts": evaluate_alerts(latest_metrics),
        "alert_thresholds": ALERT_THRESHOLDS,
    }


@router.get("/reports/cash-flow")
def cash_flow_report(
    start_date: date | None = None,
    end_date: date | None = None,
    currency: str | None = None,
    account_id: int | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    from app.services.financial_reports import cash_flow_report as build_cash_flow_report

    period_start = start_date or date(date.today().year, 1, 1)
    period_end = end_date or date.today()

    if period_start > period_end:
        raise HTTPException(
            status_code=400,
            detail="start_date must be before or equal to end_date",
        )

    return build_cash_flow_report(
        db=db,
        owner_id=user.id,
        is_superuser=user.is_superuser,
        start_date=period_start,
        end_date=period_end,
        currency=currency,
        account_id=account_id,
    )


@router.get("/reports/business")
def business_reports_endpoint(
    start_date: date | None = None,
    end_date: date | None = None,
    currency: str | None = Query(None),
    customer: str | None = Query(None),
    supplier: str | None = Query(None),
    category: str | None = Query(None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    from app.services.business_reports import build_business_report

    finish = end_date or date.today()
    begin = start_date or date(finish.year, 1, 1)

    if begin > finish:
        raise HTTPException(status_code=400, detail="Invalid report date range")

    return build_business_report(
        db=db,
        owner_id=None if user.is_superuser else user.id,
        currency_owner_id=user.id,
        start_date=begin,
        end_date=finish,
        currency=currency,
        customer=customer,
        supplier=supplier,
        category=category,
    )


@router.get("/reports/business/export")
def export_business_reports(
    format: str = Query("xlsx", pattern="^(xlsx|pdf)$"),
    start_date: date | None = None,
    end_date: date | None = None,
    currency: str | None = Query(None),
    customer: str | None = Query(None),
    supplier: str | None = Query(None),
    category: str | None = Query(None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    from io import BytesIO
    from fastapi.responses import StreamingResponse
    from app.services.business_reports import build_business_report

    finish = end_date or date.today()
    begin = start_date or date(finish.year, 1, 1)

    if begin > finish:
        raise HTTPException(status_code=400, detail="Invalid report date range")

    report = build_business_report(
        db=db,
        owner_id=None if user.is_superuser else user.id,
        currency_owner_id=user.id,
        start_date=begin,
        end_date=finish,
        currency=currency,
        customer=customer,
        supplier=supplier,
        category=category,
    )

    output = BytesIO()
    filename = f"business-report-{begin.isoformat()}-{finish.isoformat()}"
    profile = db.query(CompanyProfile).filter(CompanyProfile.id == 1).first()
    company = _doc_profile_snapshot(profile) if profile else {}
    company_name = (
        company.get("display_name")
        or company.get("legal_company_name")
        or company.get("brand_name")
        or ""
    )
    company_address = " · ".join(filter(None, [
        company.get("street_address", ""),
        company.get("postal_code", ""),
        company.get("city", ""),
        company.get("country", ""),
    ]))
    company_details = [
        value for value in (
            company.get("brand_name", ""),
            company_name,
            "Legal name: " + company["legal_company_name"]
            if company.get("legal_company_name") and company["legal_company_name"] != company_name else "",
            company_address,
            "Industry: " + company["industry"] if company.get("industry") else "",
            company.get("business_email", ""),
            company.get("phone_number", ""),
            company.get("website", ""),
            "Tax ID: " + company["registration_tax_id"] if company.get("registration_tax_id") else "",
            "VAT: " + company["vat_number"] if company.get("vat_number") else "",
        ) if value
    ]
    logo_uri = company.get("logo_data_uri", "")
    logo_bytes = (
        base64.b64decode(logo_uri.split(",", 1)[1], validate=True)
        if logo_uri.startswith("data:image/png;base64,") else None
    )

    if format == "xlsx":
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill

        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Business Reports"

        if logo_bytes:
            try:
                from openpyxl.drawing.image import Image as ExcelImage
                logo = ExcelImage(io.BytesIO(logo_bytes))
                scale = min(180 / logo.width, 65 / logo.height, 1)
                logo.width = int(logo.width * scale)
                logo.height = int(logo.height * scale)
                sheet.add_image(logo, "A1")
                sheet.row_dimensions[1].height = max(48, logo.height * 0.75)
            except Exception:
                pass

        row = 3
        if company_details:
            sheet.cell(row=row, column=1, value=company_details[0]).font = Font(
                bold=True, size=15, color="243B53"
            )
            row += 1
            for detail in company_details[1:]:
                sheet.cell(row=row, column=1, value=detail)
                row += 1

        row += 1
        sheet.cell(row=row, column=1, value="Business Reports")
        sheet.cell(row=row, column=2, value="Currency")
        sheet.cell(row=row, column=3, value="Revenue")
        sheet.cell(row=row, column=4, value="Expenses")
        sheet.cell(row=row, column=5, value="Net Profit")

        for cell in sheet[row]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="243B53")

        for period_name in ("current", "previous"):
            sheet.append([period_name.title()])
            for currency, values in report[period_name].items():
                sheet.append([
                    period_name.title(),
                    currency,
                    values["revenue"],
                    values["expenses"],
                    values["net_profit"],
                ])

        sheet.append([])
        sheet.append(["Financial Position"])
        sheet.append(["Receivables and Payables", str(report["position"])])

        if company.get("document_footer_text"):
            footer_cell = sheet.cell(
                row=sheet.max_row + 2,
                column=1,
                value=company["document_footer_text"],
            )
            footer_cell.font = Font(italic=True, color="596579")

        for column in sheet.columns:
            letter = column[0].column_letter
            sheet.column_dimensions[letter].width = min(
                45, max(14, max(len(str(cell.value or "")) for cell in column) + 2)
            )

        workbook.save(output)
        media_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        extension = "xlsx"

    else:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle

        styles = getSampleStyleSheet()
        document = SimpleDocTemplate(output, pagesize=A4)
        content = []

        if logo_bytes:
            try:
                from reportlab.platypus import Image as ReportLabImage
                from PIL import Image as PILImage
                with PILImage.open(io.BytesIO(logo_bytes)) as logo_image:
                    logo_width, logo_height = logo_image.size
                scale = min(48 * 2.83465 / logo_width, 24 * 2.83465 / logo_height)
                content.append(ReportLabImage(
                    io.BytesIO(logo_bytes),
                    width=logo_width * scale,
                    height=logo_height * scale,
                ))
                content.append(Spacer(1, 8))
            except Exception:
                pass

        if company_details:
            content.append(Paragraph(
                html.escape(company_details[0]), styles["Heading2"]
            ))
            for detail in company_details[1:]:
                content.append(Paragraph(html.escape(detail), styles["Normal"]))
            content.append(Spacer(1, 8))

        content.append(Paragraph("Business Reports", styles["Title"]))
        content.extend([
            Paragraph(
                f"Period: {begin.isoformat()} — {finish.isoformat()}",
                styles["Normal"],
            ),
            Spacer(1, 14),
        ])

        rows = [["Period", "Currency", "Revenue", "Expenses", "Net Profit"]]
        for period_name in ("current", "previous"):
            for currency, values in report[period_name].items():
                rows.append([
                    period_name.title(),
                    currency,
                    values["revenue"],
                    values["expenses"],
                    values["net_profit"],
                ])

        table = Table(rows, repeatRows=1)
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#243B53")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.lightgrey),
            ("PADDING", (0, 0), (-1, -1), 7),
        ]))
        content.append(table)
        footer = company.get("document_footer_text", "")
        if footer:
            content.extend([
                Spacer(1, 18),
                Paragraph(html.escape(footer), styles["Italic"]),
            ])
        document.build(content)
        media_type = "application/pdf"
        extension = "pdf"

    output.seek(0)
    return StreamingResponse(
        output,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}.{extension}"'
        },
    )


# DOCUMENT AUTOMATION WORKFLOW
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, LETTER
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle


class DocumentLineItem(BaseModel):
    description: str = Field(min_length=1, max_length=500)
    quantity: Decimal = Field(gt=0)
    unit_price: Decimal = Field(ge=0)
    tax_rate: Decimal = Field(default=Decimal("0"), ge=0, le=100)


class DocumentGenerate(BaseModel):
    template_id: int
    customer_id: int
    document_date: date
    due_date: date | None = None
    line_items: list[DocumentLineItem] = Field(min_length=1, max_length=500)
    notes: str | None = Field(default=None, max_length=10000)
    company_name: str | None = Field(default=None, max_length=255)
    company_address: str | None = Field(default=None, max_length=1000)
    reference: str | None = Field(default=None, max_length=100)


class DocumentDraftUpdate(BaseModel):
    document_date: date | None = None
    due_date: date | None = None
    line_items: list[DocumentLineItem] | None = Field(default=None, max_length=500)
    notes: str | None = Field(default=None, max_length=10000)
    reference: str | None = Field(default=None, max_length=100)


def _doc_visible(db: Session, document_id: int, user: User):
    item = visible_records(db, "documents", user).filter(
        OfficeRecord.id == document_id
    ).first()
    if item is None:
        raise HTTPException(status_code=404, detail="Document not found.")
    return item


def _doc_money(value):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise HTTPException(status_code=422, detail="Invalid monetary value.")
    if not result.is_finite():
        raise HTTPException(status_code=422, detail="Invalid monetary value.")
    return result.quantize(Decimal("0.01"))


def _doc_calculate(lines):
    normalized = []
    subtotal = Decimal("0")
    tax_total = Decimal("0")
    for raw in lines:
        qty = _doc_money(raw.get("quantity", 0))
        price = _doc_money(raw.get("unit_price", 0))
        tax_rate = _doc_money(raw.get("tax_rate", 0))
        if qty <= 0 or price < 0 or tax_rate < 0 or tax_rate > 100:
            raise HTTPException(status_code=422, detail="Invalid line item values.")
        net = (qty * price).quantize(Decimal("0.01"))
        tax = (net * tax_rate / Decimal("100")).quantize(Decimal("0.01"))
        subtotal += net
        tax_total += tax
        normalized.append({
            "description": str(raw.get("description", "")).strip(),
            "quantity": str(qty),
            "unit_price": str(price),
            "tax_rate": str(tax_rate),
            "net_amount": str(net),
            "tax_amount": str(tax),
            "total_amount": str(net + tax),
        })
    return (
        normalized,
        subtotal.quantize(Decimal("0.01")),
        tax_total.quantize(Decimal("0.01")),
        (subtotal + tax_total).quantize(Decimal("0.01")),
    )


def _doc_render_html(template_html, values, lines):
    rows = "".join(
        "<tr><td>{}</td><td>{}</td><td>{} {}</td><td>{} {}</td></tr>".format(
            html.escape(x["description"]),
            html.escape(x["quantity"]),
            html.escape(values["currency"]),
            html.escape(x["unit_price"]),
            html.escape(values["currency"]),
            html.escape(x["total_amount"]),
        )
        for x in lines
    )
    values = dict(values)
    values["line_items"] = rows

    logo_uri = values.get("logo_data_uri", "")
    logo_html = ""
    if logo_uri.startswith("data:image/png;base64,"):
        logo_html = (
            '<img src="' + logo_uri +
            '" alt="Company logo" '
            'style="max-width:180px;max-height:80px;object-fit:contain;">'
        )

    values["company_logo"] = logo_html
    rendered = template_html
    for key, value in values.items():
        if key != "logo_data_uri":
            rendered = rendered.replace("{{" + key + "}}", str(value))

    rendered = re.sub(r"\{\{[^{}]+\}\}", "", rendered)

    brand_name = values.get("brand_name", "")
    company_meta = [
        ("Legal name", values.get("legal_company_name", "")),
        ("Display name", values.get("display_name", "")),
        ("Industry", values.get("industry", "")),
        ("Tax ID", values.get("registration_tax_id", "")),
        ("VAT", values.get("vat_number", "")),
        ("Address", values.get("street_address", "")),
        ("City", values.get("city", "")),
        ("Postal code", values.get("postal_code", "")),
        ("Country", values.get("country", "")),
        ("Email", values.get("business_email", "")),
        ("Phone", values.get("phone_number", "")),
        ("Website", values.get("website", "")),
    ]
    company_meta_html = "".join(
        '<div style="font-size:11px;color:#596579;">'
        + label + ': ' + value + '</div>'
        for label, value in company_meta if value
    )
    if logo_html or brand_name or company_meta_html:
        rendered = (
            '<div style="margin-bottom:24px;padding-bottom:14px;'
            'border-bottom:1px solid #d8dee8;">'
            '<div style="display:flex;align-items:center;gap:18px;">'
            + logo_html
            + (
                '<strong style="font-size:20px;">' + brand_name + '</strong>'
                if brand_name else ""
            )
            + '</div>' + company_meta_html + '</div>' + rendered
        )

    footer = values.get("document_footer_text", "")
    if footer:
        rendered += (
            '<footer style="margin-top:32px;padding-top:12px;'
            'border-top:1px solid #d8dee8;font-size:11px;color:#596579;">'
            + footer + '</footer>'
        )
    return rendered


def _doc_logo_data_uri(logo_url):
    """Load a bounded company logo from local storage or an approved remote URL."""
    if not logo_url:
        return ""

    value = logo_url.strip()

    if value.startswith("/static/company-logos/"):
        filename = value.rsplit("/", 1)[-1]
        if not re.fullmatch(r"[a-f0-9]{32}\\.(png|jpg|webp)", filename):
            return ""
        logo_path = (
            Path(__file__).resolve().parent.parent
            / "static" / "company-logos" / filename
        )
        try:
            data = logo_path.read_bytes()
            if not data or len(data) > 5 * 1024 * 1024:
                return ""
            mime = {
                ".png": "image/png",
                ".jpg": "image/jpeg",
                ".webp": "image/webp",
            }[logo_path.suffix]
            return f"data:{mime};base64," + base64.b64encode(data).decode("ascii")
        except (OSError, KeyError):
            return ""

    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.username
            or parsed.password
        ):
            return ""

        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        addresses = socket.getaddrinfo(
            parsed.hostname, port, type=socket.SOCK_STREAM
        )
        if not addresses:
            return ""

        resolved = {ipaddress.ip_address(item[4][0]) for item in addresses}
        if any(
            ip.is_unspecified or ip.is_multicast or ip.is_link_local or ip.is_reserved
            for ip in resolved
        ):
            return ""

        local_target = all(ip.is_private or ip.is_loopback for ip in resolved)
        public_target = all(ip.is_global for ip in resolved)

        if not (
            local_target
            or (public_target and parsed.scheme == "https" and port == 443)
        ):
            return ""

        request = urllib.request.Request(
            logo_url,
            headers={"User-Agent": "MERIDIAN-Document-Renderer/1.0"},
        )

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None

        opener = urllib.request.build_opener(NoRedirect)
        with opener.open(request, timeout=6) as response:
            if response.headers.get_content_type() not in (
                "image/png", "image/jpeg", "image/webp"
            ):
                return ""
            raw = response.read(3 * 1024 * 1024 + 1)

        if not raw or len(raw) > 3 * 1024 * 1024:
            return ""

        from PIL import Image
        with Image.open(io.BytesIO(raw)) as image:
            if image.width * image.height > 20_000_000:
                return ""
            image.load()
            normalized = image.convert("RGBA")
            output = io.BytesIO()
            normalized.save(output, format="PNG")

        encoded = base64.b64encode(output.getvalue()).decode("ascii")
        return "data:image/png;base64," + encoded
    except Exception:
        return ""


def _doc_company_address(profile):
    if not profile:
        return ""
    return ", ".join(
        value for value in (
            profile.street_address,
            profile.city,
            profile.postal_code,
            profile.country,
        ) if value
    )


def _doc_profile_snapshot(profile):
    if not profile:
        return {}
    return {
        "legal_company_name": profile.legal_company_name or "",
        "display_name": profile.display_name or "",
        "registration_tax_id": profile.registration_tax_id or "",
        "vat_number": profile.vat_number or "",
        "business_email": profile.business_email or "",
        "phone_number": profile.phone_number or "",
        "website": profile.website or "",
        "industry": profile.industry or "",
        "street_address": profile.street_address or "",
        "city": profile.city or "",
        "postal_code": profile.postal_code or "",
        "country": profile.country or "",
        "logo_url": profile.logo_url or "",
        "logo_data_uri": _doc_logo_data_uri(profile.logo_url or ""),
        "brand_name": html.escape(profile.brand_name or ""),
        "document_footer_text": html.escape(profile.document_footer_text or ""),
    }


def _doc_html_brand_values(data):
    return {
        "logo_data_uri": data.get("logo_data_uri", ""),
        "brand_name": data.get("brand_name", ""),
        "document_footer_text": data.get("document_footer_text", ""),
        "legal_company_name": html.escape(data.get("legal_company_name", "")),
        "display_name": html.escape(data.get("display_name", "")),
        "registration_tax_id": html.escape(data.get("registration_tax_id", "")),
        "vat_number": html.escape(data.get("vat_number", "")),
        "business_email": html.escape(data.get("business_email", "")),
        "phone_number": html.escape(data.get("phone_number", "")),
        "website": html.escape(data.get("website", "")),
        "industry": html.escape(data.get("industry", "")),
        "street_address": html.escape(data.get("street_address", "")),
        "city": html.escape(data.get("city", "")),
        "postal_code": html.escape(data.get("postal_code", "")),
        "country": html.escape(data.get("country", "")),
    }


def _doc_pdf_bytes(data):
    buffer = io.BytesIO()
    pagesize = A4 if data.get("page_size", "A4") == "A4" else LETTER
    pdf = SimpleDocTemplate(
        buffer, pagesize=pagesize, rightMargin=18*mm, leftMargin=18*mm,
        topMargin=18*mm, bottomMargin=18*mm,
        title=data.get("document_number", "Document")
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "DocTitle", parent=styles["Title"],
        textColor=colors.HexColor("#23344d")
    )
    story = []
    logo_uri = data.get("logo_data_uri", "")
    if logo_uri.startswith("data:image/png;base64,"):
        try:
            from reportlab.platypus import Image as ReportLabImage
            logo_bytes = base64.b64decode(
                logo_uri.split(",", 1)[1], validate=True
            )
            from PIL import Image as PILImage
            with PILImage.open(io.BytesIO(logo_bytes)) as logo_image:
                logo_width, logo_height = logo_image.size
            max_width, max_height = 48 * mm, 24 * mm
            scale = min(max_width / logo_width, max_height / logo_height)
            story.append(ReportLabImage(
                io.BytesIO(logo_bytes),
                width=logo_width * scale,
                height=logo_height * scale,
            ))
            story.append(Spacer(1, 4 * mm))
        except Exception:
            pass

    story.extend([
        Paragraph(html.escape(data.get("document_type", "Business Document").title()), title_style),
        Spacer(1, 5*mm),
        Paragraph("<b>{}</b>".format(html.escape(data.get("document_number", ""))), styles["Heading2"]),
        Paragraph("Date: {}".format(html.escape(data.get("document_date", ""))), styles["Normal"]),
        Paragraph("Due date: {}".format(html.escape(data.get("due_date") or "—")), styles["Normal"]),
        Spacer(1, 8*mm),
        Spacer(1, 8*mm),
    ])

    if data.get("brand_name"):
        story.append(Paragraph(
            html.escape(data["brand_name"]), styles["Heading2"]
        ))

    legal_name = data.get("legal_company_name") or data.get("company_name") or ""
    if legal_name:
        story.append(Paragraph(
            "<b>{}</b>".format(html.escape(legal_name)), styles["Normal"]
        ))

    if data.get("display_name") and data["display_name"] != legal_name:
        story.append(Paragraph(
            "Display name: " + html.escape(data["display_name"]),
            styles["Normal"],
        ))

    if data.get("company_address"):
        story.append(Paragraph(
            html.escape(data["company_address"]), styles["Normal"]
        ))

    for label, key in (
        ("Industry", "industry"),
        ("Tax ID", "registration_tax_id"),
        ("VAT", "vat_number"),
        ("Email", "business_email"),
        ("Phone", "phone_number"),
        ("Website", "website"),
    ):
        if data.get(key):
            story.append(Paragraph(
                label + ": " + html.escape(str(data[key])), styles["Normal"]
            ))

    story.extend([
        Spacer(1, 8*mm),
        Paragraph("<b>Bill to</b>", styles["Heading3"]),
        Paragraph(html.escape(data.get("customer_name") or ""), styles["Normal"]),
        Paragraph(html.escape(data.get("customer_address") or ""), styles["Normal"]),
        Paragraph(html.escape(data.get("customer_email") or ""), styles["Normal"]),
        Spacer(1, 8*mm),
    ])
    rows = [["Description", "Qty", "Unit price", "Tax", "Total"]]
    for line in data.get("line_items", []):
        rows.append([
            Paragraph(html.escape(line["description"]), styles["BodyText"]),
            line["quantity"],
            "{} {}".format(data["currency"], line["unit_price"]),
            "{}%".format(line["tax_rate"]),
            "{} {}".format(data["currency"], line["total_amount"]),
        ])
    table = Table(rows, colWidths=[75*mm, 18*mm, 30*mm, 18*mm, 30*mm], repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#23344d")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#d5dbe3")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f4f6f9")]),
        ("ALIGN", (1, 1), (-1, -1), "RIGHT"),
        ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
    ]))
    story.extend([table, Spacer(1, 8*mm)])
    totals = [
        ["Subtotal", "{} {}".format(data["currency"], data["subtotal"])],
        ["Tax", "{} {}".format(data["currency"], data["tax_amount"])],
        ["Total", "{} {}".format(data["currency"], data["total_amount"])],
    ]
    total_table = Table(totals, colWidths=[120*mm, 45*mm], hAlign="RIGHT")
    total_table.setStyle(TableStyle([
        ("ALIGN", (1, 0), (1, -1), "RIGHT"),
        ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
        ("LINEABOVE", (0, -1), (-1, -1), 1, colors.HexColor("#23344d")),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    story.extend([total_table, Spacer(1, 10*mm)])
    if data.get("notes"):
        story.append(Paragraph("<b>Notes</b>", styles["Heading4"]))
        story.append(Paragraph(html.escape(data["notes"]).replace("\n", "<br/>"), styles["BodyText"]))
    footer_text = data.get("document_footer_text") or ""
    if footer_text:
        story.extend([
            Spacer(1, 10 * mm),
            Paragraph(html.escape(footer_text), styles["Italic"]),
        ])
    pdf.build(story)
    return buffer.getvalue()


@router.get("/documents/dashboard")
def document_dashboard(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    query = visible_records(db, "documents", user)
    total = query.count()
    counts = {
        state: query.filter(OfficeRecord.status == state).count()
        for state in ("draft", "final", "archived")
    }
    recent = query.order_by(OfficeRecord.updated_at.desc()).limit(8).all()
    type_rows = db.query(
        literal_column("office_records.data ->> 'document_type'"),
        func.count(OfficeRecord.id)
    ).filter(OfficeRecord.kind == "documents")
    if not user.is_superuser:
        type_rows = type_rows.filter(OfficeRecord.owner_id == user.id)
    return {
        "total": total, **counts,
        "recent": [record_dict(x) for x in recent],
        "types": [
            {"document_type": t or "Other", "count": n}
            for t, n in type_rows.group_by(literal_column("office_records.data ->> 'document_type'")).all()
        ],
    }


@router.get("/documents/customers")
def document_customers(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    rows = visible_records(db, "customers", user).filter(
        OfficeRecord.status == "active"
    ).order_by(OfficeRecord.title.asc()).all()
    return [{
        "id": x.id, "title": x.title,
        "company": (x.data or {}).get("company", ""),
        "email": (x.data or {}).get("email", ""),
        "phone": (x.data or {}).get("phone", ""),
        "contact": (x.data or {}).get("contact", ""),
        "address": (x.data or {}).get("address", ""),
    } for x in rows]


@router.get("/documents/templates")
def document_templates(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    rows = visible_records(db, "document_templates", user).filter(
        OfficeRecord.status == "active"
    ).order_by(OfficeRecord.title.asc()).all()
    return [record_dict(x) for x in rows]


@router.post("/documents/generate", status_code=status.HTTP_201_CREATED)
def generate_document(payload: DocumentGenerate, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    locked_user = db.query(User).filter(User.id == user.id).with_for_update().first()
    if locked_user is None:
        raise HTTPException(status_code=401, detail="User not found.")

    template = visible_records(db, "document_templates", user).filter(
        OfficeRecord.id == payload.template_id,
        OfficeRecord.status == "active",
    ).first()
    if template is None:
        raise HTTPException(status_code=404, detail="Active document template not found.")

    customer = visible_records(db, "customers", user).filter(
        OfficeRecord.id == payload.customer_id,
        OfficeRecord.status == "active",
    ).first()
    if customer is None:
        raise HTTPException(status_code=404, detail="Active customer not found.")

    template_data = template.data or {}
    doc_type = template_data.get("template_type")
    prefixes = {"invoice": "INV", "quotation": "QUO", "order": "ORD", "contract": "CON"}
    if doc_type not in prefixes:
        raise HTTPException(status_code=422, detail="Template document type is invalid.")

    currency = get_base_currency(db, user.id)

    lines, subtotal, tax_amount, total_amount = _doc_calculate(
        [line.model_dump() for line in payload.line_items]
    )
    year = payload.document_date.year
    prefix = prefixes[doc_type]
    existing = visible_records(db, "documents", user).all()
    sequence = 0
    for record in existing:
        match = re.fullmatch(
            rf"{prefix}-{year}-(\d{{4,}})",
            str((record.data or {}).get("document_number", ""))
        )
        if match:
            sequence = max(sequence, int(match.group(1)))
    number = f"{prefix}-{year}-{sequence + 1:04d}"

    customer_data = customer.data or {}
    company_profile = db.query(CompanyProfile).filter(CompanyProfile.id == 1).first()
    company_data = _doc_profile_snapshot(company_profile)
    profile_company_name = (
        company_data.get("display_name")
        or company_data.get("legal_company_name")
        or company_data.get("brand_name")
        or ""
    )
    profile_company_address = _doc_company_address(company_profile)
    resolved_company_name = (payload.company_name or "").strip() or profile_company_name
    resolved_company_address = (payload.company_address or "").strip() or profile_company_address

    snapshot = {
        "workflow_version": 1,
        "document_type": doc_type,
        "document_number": number,
        "template_id": template.id,
        "template_name": template.title,
        "template_version": template.updated_at.isoformat() if template.updated_at else None,
        "template_html": template_data.get("html_content", ""),
        "page_size": template_data.get("page_size", "A4"),
        "customer_id": customer.id,
        "customer_name": customer.title,
        "customer_company": customer_data.get("company", ""),
        "customer_address": customer_data.get("address", ""),
        "customer_email": customer_data.get("email", ""),
        "customer_phone": customer_data.get("phone", ""),
        **company_data,
        "company_name": resolved_company_name,
        "company_address": resolved_company_address,
        "document_date": payload.document_date.isoformat(),
        "due_date": payload.due_date.isoformat() if payload.due_date else None,
        "currency": currency,
        "line_items": lines,
        "subtotal": str(subtotal),
        "tax_amount": str(tax_amount),
        "total_amount": str(total_amount),
        "notes": payload.notes or "",
        "reference": payload.reference or "",
        "history": [{
            "event": "created", "user_id": user.id,
            "at": datetime.now(timezone.utc).isoformat(),
            "details": {"document_number": number},
        }],
    }
    snapshot["rendered_html"] = _doc_render_html(
        snapshot["template_html"],
        {
            "company_name": html.escape(snapshot["company_name"]),
            "company_address": html.escape(snapshot["company_address"]),
            "customer_name": html.escape(snapshot["customer_name"]),
            "customer_address": html.escape(snapshot["customer_address"]),
            "customer_email": html.escape(snapshot["customer_email"]),
            "document_number": html.escape(number),
            "document_date": html.escape(snapshot["document_date"]),
            "reference": html.escape(snapshot["reference"]),
            "currency": html.escape(currency),
            "total_amount": html.escape(str(total_amount)),
            "notes": html.escape(snapshot["notes"]),
            **_doc_html_brand_values(snapshot),
        },
        lines,
    )
    item = OfficeRecord(
        kind="documents", title=number, status="draft",
        data=snapshot, notes=payload.notes, owner_id=user.id,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return record_dict(item)


@router.get("/documents/{document_id}")
def get_document(document_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return record_dict(_doc_visible(db, document_id, user))


@router.patch("/documents/{document_id}")
def update_document_draft(document_id: int, payload: DocumentDraftUpdate, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    item = _doc_visible(db, document_id, user)
    if item.status != "draft":
        raise HTTPException(status_code=409, detail="Only draft documents can be edited.")

    data = dict(item.data or {})
    changes = payload.model_dump(exclude_unset=True)
    if "document_date" in changes and changes["document_date"]:
        data["document_date"] = changes["document_date"].isoformat()
    if "due_date" in changes:
        data["due_date"] = changes["due_date"].isoformat() if changes["due_date"] else None
    data["currency"] = get_base_currency(db, user.id)
    if "notes" in changes:
        data["notes"] = changes["notes"] or ""
    if "reference" in changes:
        data["reference"] = changes["reference"] or ""
    if "line_items" in changes and changes["line_items"] is not None:
        lines, subtotal, tax_amount, total_amount = _doc_calculate(
            changes["line_items"]
        )
        data.update(
            line_items=lines, subtotal=str(subtotal),
            tax_amount=str(tax_amount), total_amount=str(total_amount)
        )

    data.setdefault("history", []).append({
        "event": "updated", "user_id": user.id,
        "at": datetime.now(timezone.utc).isoformat(),
        "details": {"fields": sorted(changes.keys())},
    })
    data["rendered_html"] = _doc_render_html(
        data.get("template_html", ""),
        {
            "company_name": html.escape(data.get("company_name", "")),
            "company_address": html.escape(data.get("company_address", "")),
            "customer_name": html.escape(data.get("customer_name", "")),
            "customer_address": html.escape(data.get("customer_address", "")),
            "customer_email": html.escape(data.get("customer_email", "")),
            "document_number": html.escape(data.get("document_number", "")),
            "document_date": html.escape(data.get("document_date", "")),
            "reference": html.escape(data.get("reference", "")),
            "currency": html.escape(data.get("currency", "")),
            "total_amount": html.escape(data.get("total_amount", "")),
            "notes": html.escape(data.get("notes", "")),
            **_doc_html_brand_values(data),
        },
        data.get("line_items", []),
    )
    item.data = data
    item.title = data.get("document_number", item.title)
    item.notes = data.get("notes") or None
    db.commit()
    db.refresh(item)
    return record_dict(item)


@router.get("/documents/{document_id}/preview", response_class=HTMLResponse)
def preview_document(document_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    item = _doc_visible(db, document_id, user)
    rendered = (item.data or {}).get("rendered_html")
    if not rendered:
        raise HTTPException(status_code=404, detail="Document preview is unavailable.")
    return HTMLResponse(
        content=rendered,
        headers={
            "Content-Security-Policy": (
                "sandbox; default-src 'none'; img-src data:; "
                "style-src 'unsafe-inline'; font-src data:; "
                "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
            ),
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
        },
    )


@router.get("/documents/{document_id}/pdf")
def download_document_pdf(document_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    item = _doc_visible(db, document_id, user)
    data = item.data or {}
    filename = re.sub(
        r"[^A-Za-z0-9_.-]", "_",
        data.get("document_number", f"document-{item.id}")
    ) + ".pdf"

    storage_key = data.get("pdf_storage_key")
    if storage_key:
        upload_root = Path(settings.upload_dir).resolve()
        stored_path = (upload_root / storage_key).resolve()
        if upload_root not in stored_path.parents or not stored_path.is_file():
            raise HTTPException(status_code=404, detail="Stored document PDF is unavailable.")
        content = stored_path.read_bytes()
        expected_hash = data.get("pdf_sha256")
        if expected_hash and hashlib.sha256(content).hexdigest() != expected_hash:
            raise HTTPException(status_code=500, detail="Stored document PDF failed integrity verification.")
    else:
        content = _doc_pdf_bytes(data)

    return Response(
        content=content, media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )




def _doc_sync_finalized_invoice(db, item, data, pdf_bytes, user):
    """Register finalized invoice documents in the standard invoice workflow."""
    from datetime import date, datetime
    from decimal import Decimal, InvalidOperation
    from pathlib import Path
    import hashlib
    import json
    import uuid

    if not isinstance(data, dict):
        raise HTTPException(status_code=422, detail="Document data is invalid.")

    document_type = str(data.get("document_type") or "").strip().lower()
    if document_type != "invoice":
        return

    existing_id = data.get("invoice_id")
    if existing_id:
        existing = db.query(Invoice).filter(Invoice.id == existing_id).first()
        if existing:
            return
        raise HTTPException(status_code=409, detail="Linked invoice record is missing.")

    def money(value):
        try:
            amount = Decimal(str(value if value is not None else "0"))
            return amount if amount.is_finite() and amount >= 0 else Decimal("0")
        except (InvalidOperation, ValueError, TypeError):
            return Decimal("0")

    def parse_date(value):
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        if isinstance(value, str):
            try:
                return date.fromisoformat(value[:10])
            except ValueError:
                return None
        return None

    number = data.get("document_number") or data.get("invoice_number")
    customer_name = data.get("customer_name")
    if not number or not customer_name:
        raise HTTPException(
            status_code=422,
            detail="Invoice requires a document number and customer name."
        )

    subtotal = money(data.get("subtotal"))
    tax_amount = money(data.get("tax_amount"))
    total = money(data.get("total_amount"))
    if total <= 0:
        total = subtotal + tax_amount
    if total <= 0:
        raise HTTPException(
            status_code=422,
            detail="Invoice requires a positive total amount."
        )
    if subtotal == 0 and tax_amount == 0:
        subtotal = total

    currency = str(data.get("currency") or get_base_currency(db, user.id)).strip().upper()
    if len(currency) != 3 or not currency.isalpha():
        raise HTTPException(status_code=422, detail="Invalid invoice currency.")

    pdf_bytes = bytes(pdf_bytes)
    fingerprint = hashlib.sha256(pdf_bytes).hexdigest()
    duplicate = db.query(Invoice).filter(
        Invoice.duplicate_fingerprint == fingerprint
    ).first()
    if duplicate:
        raise HTTPException(
            status_code=409,
            detail=f"This PDF is already registered as invoice #{duplicate.id}."
        )

    invoice_date = parse_date(data.get("document_date")) or date.today()
    due_date = parse_date(data.get("due_date")) or invoice_date

    upload_dir = Path(settings.upload_dir).resolve()
    upload_dir.mkdir(parents=True, exist_ok=True)
    stored_filename = f"document-{item.id}-{uuid.uuid4().hex}.pdf"
    invoice_path = upload_dir / stored_filename
    invoice_path.write_bytes(pdf_bytes)

    extraction = {
        "document_type": "invoice",
        "document_number": str(number),
        "customer_name": str(customer_name),
        "customer_address": data.get("customer_address"),
        "customer_email": data.get("customer_email"),
        "line_items": data.get("line_items") or [],
        "subtotal": str(subtotal),
        "tax_amount": str(tax_amount),
        "total_amount": str(total),
        "currency": currency,
    }

    try:
        invoice = Invoice(
            direction="outgoing",
            invoice_number=str(number),
            supplier_name=str(customer_name),
            supplier_email=data.get("customer_email"),
            invoice_date=invoice_date,
            due_date=due_date,
            currency=currency,
            subtotal=subtotal,
            tax_amount=tax_amount,
            total_amount=total,
            status="pending_review",
            payment_status="unpaid",
            original_filename=f"{number}.pdf",
            stored_filename=stored_filename,
            file_path=str(invoice_path),
            duplicate_fingerprint=fingerprint,
            uploaded_by=user.id,
            extraction_data=json.dumps(extraction, default=str),
            review_notes=(
                "Generated by MERIDIAN Document Automation. "
                "Awaiting manual invoice review."
            ),
        )
        db.add(invoice)
        db.flush()

        db.add(InvoiceAuditEvent(
            invoice_id=invoice.id,
            user_id=user.id,
            event_type="created",
            details=f"Generated from finalized document #{item.id}; pending review.",
        ))

        data["invoice_id"] = invoice.id
        data["invoice_integration_status"] = "pending_review"
        data["invoice_pdf_filename"] = stored_filename
        item.data = data

    except Exception:
        invoice_path.unlink(missing_ok=True)
        raise


@router.post("/documents/{document_id}/finalize")
def finalize_document(document_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    _doc_visible(db, document_id, user)
    item = db.query(OfficeRecord).filter(
        OfficeRecord.id == document_id,
        OfficeRecord.kind == "documents",
    ).with_for_update().first()
    if item is None or (not user.is_superuser and item.owner_id != user.id):
        raise HTTPException(status_code=404, detail="Document not found.")
    if item.status != "draft":
        raise HTTPException(status_code=409, detail="Only draft documents can be finalized.")
    data = dict(item.data or {})
    if not data.get("document_number") or not data.get("line_items"):
        raise HTTPException(status_code=422, detail="Document is incomplete.")

    try:
        lines, subtotal, tax_amount, total_amount = _doc_calculate(data["line_items"])
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=422, detail="Document line items are invalid.")

    data.update(
        line_items=lines,
        subtotal=str(subtotal),
        tax_amount=str(tax_amount),
        total_amount=str(total_amount),
        currency=get_base_currency(db, user.id),
    )

    data["rendered_html"] = _doc_render_html(
        data.get("template_html", ""),
        {
            "company_name": html.escape(data.get("company_name", "")),
            "company_address": html.escape(data.get("company_address", "")),
            "customer_name": html.escape(data.get("customer_name", "")),
            "customer_address": html.escape(data.get("customer_address", "")),
            "customer_email": html.escape(data.get("customer_email", "")),
            "document_number": html.escape(data.get("document_number", "")),
            "document_date": html.escape(data.get("document_date", "")),
            "reference": html.escape(data.get("reference", "")),
            "currency": html.escape(data.get("currency", "")),
            "total_amount": html.escape(data.get("total_amount", "")),
            "notes": html.escape(data.get("notes", "")),
            **_doc_html_brand_values(data),
        },
        data["line_items"],
    )

    timestamp = datetime.now(timezone.utc).isoformat()

    upload_root = Path(settings.upload_dir).resolve()
    relative_key = Path("document-automation") / str(user.id) / f"document-{item.id}.pdf"
    pdf_path = (upload_root / relative_key).resolve()
    if upload_root not in pdf_path.parents:
        raise HTTPException(status_code=500, detail="Invalid document storage path.")

    temporary_path = pdf_path.with_suffix(".pdf.tmp")
    try:
        pdf_path.parent.mkdir(parents=True, exist_ok=True)
        pdf_bytes = _doc_pdf_bytes(data)
        pdf_sha256 = hashlib.sha256(pdf_bytes).hexdigest()
        temporary_path.write_bytes(pdf_bytes)
        temporary_path.replace(pdf_path)

        data["pdf_storage_key"] = relative_key.as_posix()
        data["pdf_generated_at"] = timestamp
        data["pdf_sha256"] = pdf_sha256
        data["pdf_size_bytes"] = len(pdf_bytes)
        data.setdefault("history", []).append({
            "event": "finalized", "user_id": user.id,
            "at": timestamp,
            "details": {"document_number": data["document_number"], "pdf_saved": True},
        })
        data["finalized_at"] = timestamp
        data["finalized_by"] = user.id
        item.data = data
        item.status = "final"
        _doc_sync_finalized_invoice(db, item, data, pdf_bytes, user)
        db.commit()
        db.refresh(item)
        return record_dict(item)
    except Exception:
        db.rollback()
        for candidate in (temporary_path, pdf_path):
            try:
                candidate.unlink(missing_ok=True)
            except OSError:
                pass
        raise HTTPException(
            status_code=500,
            detail="Document finalization failed. The document remains a draft.",
        )


@router.get("/documents/{document_id}/history")
def document_history(document_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    item = _doc_visible(db, document_id, user)
    return (item.data or {}).get("history", [])


@router.post("/documents/{document_id}/archive")
def archive_document(document_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    item = _doc_visible(db, document_id, user)
    if item.status == "archived":
        raise HTTPException(status_code=409, detail="Document is already archived.")
    data = dict(item.data or {})
    data["history"] = list(data.get("history", []))
    data["history"].append({
        "event": "archived", "user_id": user.id,
        "at": datetime.now(timezone.utc).isoformat(),
        "details": {},
    })
    item.data = data
    item.status = "archived"
    db.commit()
    db.refresh(item)
    return record_dict(item)


def main_dashboard(
    start_date: date | None = None,
    end_date: date | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Central business dashboard with all financial values in Base Currency."""
    from collections import defaultdict
    from decimal import Decimal
    from sqlalchemy import func
    from app.models.invoice import Invoice
    from app.models.financial_record import FinancialRecord
    from app.services.currency import get_base_currency, convert_amount
    from app.services.receivables_payables import build_receivables_payables
    from app.services.financial_reports import (
        cash_flow_report as build_cash_flow_report,
    )

    today = date.today()
    start = start_date
    end = end_date or today
    base_currency = get_base_currency(db, user.id)
    missing_fx = set()

    def amount(value):
        return Decimal(str(value or 0))

    def to_base(value, currency, on_date):
        currency = str(currency or base_currency).strip().upper()
        if currency == base_currency:
            return amount(value)
        try:
            converted, _rate = convert_amount(
                db, user.id, value, currency, base_currency, on_date or end
            )
            return amount(converted)
        except (ValueError, ArithmeticError):
            missing_fx.add(currency)
            return None

    def rows_from_totals(totals):
        total = Decimal("0")
        for currency, value in totals.items():
            converted = to_base(value, currency, end)
            if converted is not None:
                total += converted
        return [{"currency": base_currency, "amount": float(total)}]

    def period_filter(query, field):
        if start:
            query = query.filter(field >= start)
        if end:
            query = query.filter(field <= end)
        return query

    # Invoice counts and invoice value, converted using each invoice date.
    invoice_query = db.query(Invoice).filter(
        Invoice.uploaded_by == user.id
    )
    invoice_query = period_filter(invoice_query, Invoice.invoice_date)
    invoices = invoice_query.order_by(
        Invoice.invoice_date.desc(), Invoice.id.desc()
    ).all()

    invoice_count = len(invoices)
    paid_count = sum(1 for inv in invoices if inv.payment_status == "paid")
    overdue_count = sum(
        1 for inv in invoices
        if inv.due_date and inv.due_date < today
        and inv.payment_status != "paid"
    )

    invoice_totals = defaultdict(Decimal)
    for inv in invoices:
        converted = to_base(
            inv.total_amount, inv.currency, inv.invoice_date or today
        )
        if converted is not None:
            invoice_totals[base_currency] += converted

    # Financial records are converted at their transaction dates.
    financial_query = db.query(FinancialRecord).filter(
        FinancialRecord.owner_id == user.id
    )
    financial_query = period_filter(
        financial_query, FinancialRecord.record_date
    )
    records = financial_query.order_by(
        FinancialRecord.record_date.desc(), FinancialRecord.id.desc()
    ).all()

    income_total = Decimal("0")
    expense_total = Decimal("0")
    monthly = defaultdict(
        lambda: {"income": Decimal("0"), "expense": Decimal("0")}
    )

    for record in records:
        record_date = record.record_date or today
        converted = to_base(
            record.amount, record.currency, record_date
        )
        if converted is None:
            continue

        month = record_date.strftime("%Y-%m")
        if record.record_type == "income":
            income_total += converted
            monthly[month]["income"] += converted
        else:
            expense_total += converted
            monthly[month]["expense"] += converted

    income_rows = [{
        "currency": base_currency,
        "amount": float(income_total),
    }]
    expense_rows = [{
        "currency": base_currency,
        "amount": float(expense_total),
    }]
    profit_rows = [{
        "currency": base_currency,
        "amount": float(income_total - expense_total),
    }]

    # Use the canonical receivables/payables calculation:
    # payments, refunds, credit notes and advance allocations are included.
    rp_data = build_receivables_payables(
        db, owner_id=user.id, as_of=end
    )
    rp_summary = (rp_data or {}).get("summary", {})

    def convert_rp_section(section_name):
        section = rp_summary.get(section_name, {}) or {}
        by_currency = section.get("by_currency", {}) or {}
        converted_rows = []
        totals = {
            "invoiced": Decimal("0"),
            "paid": Decimal("0"),
            "outstanding": Decimal("0"),
            "overdue": Decimal("0"),
        }
        for currency, values in by_currency.items():
            values = values or {}
            for key in totals:
                converted = to_base(
                    values.get(key, 0), currency, end
                )
                if converted is not None:
                    totals[key] += converted
            converted_rows.append({
                "currency": str(currency).upper(),
                "invoiced": float(amount(values.get("invoiced", 0))),
                "paid": float(amount(values.get("paid", 0))),
                "outstanding": float(amount(values.get("outstanding", 0))),
                "overdue": float(amount(values.get("overdue", 0))),
            })
        return {
            "totals": totals,
            "by_currency": converted_rows,
            "base_currency": base_currency,
        }

    receivables = convert_rp_section("receivables")
    payables = convert_rp_section("payables")

    # Cash flow comes from actual bank transactions and recorded payments,
    # not from the profit calculation.
    cash_report = build_cash_flow_report(
        db=db,
        owner_id=user.id,
        is_superuser=user.is_superuser,
        start_date=start or date(today.year, 1, 1),
        end_date=end,
        currency=None,
        account_id=None,
    )
    cash_data = cash_report.get("cash_flow", {})
    cash_net = Decimal("0")
    cash_inflow = Decimal("0")
    cash_outflow = Decimal("0")

    for currency, value in cash_data.get(
        "net_by_currency", {}
    ).items():
        converted = to_base(value, currency, end)
        if converted is not None:
            cash_net += converted

    for currency, value in cash_data.get(
        "inflow_by_currency", {}
    ).items():
        converted = to_base(value, currency, end)
        if converted is not None:
            cash_inflow += converted

    for currency, value in cash_data.get(
        "outflow_by_currency", {}
    ).items():
        converted = to_base(value, currency, end)
        if converted is not None:
            cash_outflow += converted

    # Customer and document summaries remain sourced from their own modules.
    try:
        customer_data = customers_dashboard(db, user)
    except Exception:
        customer_data = {}

    try:
        document_data = document_dashboard(db, user)
    except Exception:
        document_data = {}

    # Operational overview: CRM, tasks, leads, inventory and local email folders.
    from app.models.inventory import (
        InventoryProduct, InventoryWarehouse, InventoryStockBalance,
    )
    from app.models.supplier import InventorySupplier
    from app.models.email_account import EmailAccount
    from app.models.email_folder_item import EmailFolderItem

    def owned_records(kind):
        query = db.query(OfficeRecord).filter(OfficeRecord.kind == kind)
        if not user.is_superuser:
            query = query.filter(OfficeRecord.owner_id == user.id)
        return query.all()

    task_records = owned_records("tasks")
    lead_records = owned_records("leads")

    task_counts = {
        state: sum(item.status == state for item in task_records)
        for state in ("open", "in_progress", "blocked", "completed", "cancelled")
    }
    overdue_tasks = 0
    for item in task_records:
        if item.status in {"completed", "cancelled"}:
            continue
        due_value = (item.data or {}).get("due_date")
        if due_value:
            try:
                if date.fromisoformat(str(due_value)[:10]) < today:
                    overdue_tasks += 1
            except (TypeError, ValueError):
                pass

    lead_counts = {
        state: sum(item.status == state for item in lead_records)
        for state in ("new", "contacted", "qualified", "proposal", "won", "lost")
    }

    supplier_query = db.query(InventorySupplier).filter(
        InventorySupplier.owner_id == user.id
    )
    supplier_total = supplier_query.count()
    supplier_active = supplier_query.filter(
        InventorySupplier.is_active.is_(True)
    ).count()

    product_total = db.query(func.count(InventoryProduct.id)).filter(
        InventoryProduct.owner_id == user.id,
        InventoryProduct.is_active.is_(True),
    ).scalar() or 0
    warehouse_total = db.query(func.count(InventoryWarehouse.id)).filter(
        InventoryWarehouse.owner_id == user.id,
        InventoryWarehouse.is_active.is_(True),
    ).scalar() or 0

    stock_rows = db.query(
        InventoryStockBalance.quantity,
        InventoryProduct.reorder_level,
        InventoryProduct.unit_cost,
        InventoryProduct.id,
    ).join(
        InventoryProduct,
        InventoryProduct.id == InventoryStockBalance.product_id,
    ).filter(
        InventoryStockBalance.owner_id == user.id,
        InventoryProduct.owner_id == user.id,
        InventoryProduct.is_active.is_(True),
    ).all()

    inventory_stock_value = Decimal("0")
    inventory_units = Decimal("0")
    low_stock_ids = set()
    for quantity, reorder_level, unit_cost, product_id in stock_rows:
        quantity = Decimal(str(quantity or 0))
        reorder_level = Decimal(str(reorder_level or 0))
        unit_cost = Decimal(str(unit_cost or 0))
        inventory_units += quantity
        inventory_stock_value += quantity * unit_cost
        if reorder_level > 0 and quantity <= reorder_level:
            low_stock_ids.add(product_id)

    email_accounts = db.query(func.count(EmailAccount.id)).filter(
        EmailAccount.user_id == user.id
    ).scalar() or 0
    email_folder_counts = {
        folder: db.query(func.count(EmailFolderItem.id)).filter(
            EmailFolderItem.owner_id == user.id,
            EmailFolderItem.folder == folder,
        ).scalar() or 0
        for folder in ("drafts", "sent", "trash")
    }

    business_overview = {
        "customers": int(customer_data.get("total", 0) or 0),
        "suppliers": supplier_total,
        "leads": len(lead_records),
        "tasks": len(task_records),
        "documents": int(document_data.get("total", 0) or 0),
        "products": product_total,
        "warehouses": warehouse_total,
    }

    supplier_names = {
        (name or "").strip()
        for (name,) in db.query(Invoice.supplier_name)
        .filter(
            Invoice.uploaded_by == user.id,
            Invoice.supplier_name.isnot(None),
            Invoice.supplier_name != "",
        )
        .distinct()
        .all()
    }

    # Recent activity amounts are converted individually at transaction date.
    activities = []
    for inv in invoices[:10]:
        converted = to_base(
            inv.total_amount, inv.currency, inv.invoice_date or today
        )
        if converted is not None:
            activities.append({
                "type": "invoice",
                "title": f"Invoice {inv.invoice_number or inv.id}",
                "description": inv.supplier_name or "Invoice",
                "date": (inv.invoice_date or today).isoformat(),
                "status": inv.payment_status or inv.status or "",
                "amount": float(converted),
                "currency": base_currency,
            })

    for record in records[:10]:
        converted = to_base(
            record.amount, record.currency, record.record_date or today
        )
        if converted is not None:
            activities.append({
                "type": "financial",
                "title": record.category or record.record_type.title(),
                "description": record.description or record.counterparty or "",
                "date": (record.record_date or today).isoformat(),
                "status": record.record_type,
                "amount": float(converted),
                "currency": base_currency,
            })

    activities.sort(
        key=lambda item: (item["date"], item["type"]), reverse=True
    )

    trends = []
    for month in sorted(monthly):
        values = monthly[month]
        trends.append({
            "month": month,
            "income": {base_currency: float(values["income"])},
            "expense": {base_currency: float(values["expense"])},
            "profit": {base_currency: float(
                values["income"] - values["expense"]
            )},
            "currencies": [base_currency],
        })

    alerts = []
    if overdue_count:
        alerts.append({
            "type": "overdue",
            "severity": "high",
            "title": "Overdue invoices",
            "value": overdue_count,
            "link": "invoices",
        })

    receivable_outstanding = receivables["totals"]["outstanding"]
    if receivable_outstanding > 0:
        alerts.append({
            "type": "receivable",
            "severity": "medium",
            "title": "Outstanding receivables",
            "value": [{
                "currency": base_currency,
                "amount": float(receivable_outstanding),
            }],
            "link": "invoices",
        })

    if missing_fx:
        alerts.append({
            "type": "missing_fx",
            "severity": "high",
            "title": "Exchange rates missing",
            "description": (
                "Some amounts were excluded from Base Currency totals "
                "because historical exchange rates are unavailable."
            ),
            "currencies": sorted(missing_fx),
            "link": "settings",
        })

    return {
        "period": {
            "start": start.isoformat() if start else None,
            "end": end.isoformat() if end else None,
        },
        "base_currency": base_currency,
        "currency_conversion": {
            "complete": not missing_fx,
            "missing_fx_currencies": sorted(missing_fx),
        },
        "executive": {
            "revenue": income_rows,
            "expenses": expense_rows,
            "net_profit": profit_rows,
            "cash_flow": [{
                "currency": base_currency,
                "amount": float(cash_net),
            }],
            "receivables": [{
                "currency": base_currency,
                "amount": float(receivable_outstanding),
            }],
            "payables": [{
                "currency": base_currency,
                "amount": float(payables["totals"]["outstanding"]),
            }],
        },
        "cash_flow": {
            "currency": base_currency,
            "inflow": float(cash_inflow),
            "outflow": float(cash_outflow),
            "net": float(cash_net),
            "source": "bank_transactions_and_recorded_payments",
            "accounts": cash_report.get("accounts", []),
        },
        "receivables_payables": {
            "receivables": receivables,
            "payables": payables,
        },
        "finance": {
            "total_invoices": invoice_count,
            "paid_invoices": paid_count,
            "unpaid_invoices": max(0, invoice_count - paid_count),
            "overdue_invoices": overdue_count,
            "invoice_totals": [{
                "currency": base_currency,
                "amount": float(invoice_totals[base_currency]),
            }],
            "income": income_rows,
            "expenses": expense_rows,
        },
        "customers": customer_data,
        "suppliers": {
            "total": supplier_total,
            "active": supplier_active,
            "outstanding": [{
                "currency": base_currency,
                "amount": float(payables["totals"]["outstanding"]),
            }],
        },
        "documents": document_data,
        "operations": {
            "tasks": {
                "total": len(task_records),
                "by_status": task_counts,
                "overdue": overdue_tasks,
            },
            "leads": {
                "total": len(lead_records),
                "by_status": lead_counts,
            },
        },
        "business_overview": business_overview,
        "inventory": {
            "available": True,
            "total_products": int(product_total),
            "stock_value": float(inventory_stock_value),
            "low_stock": len(low_stock_ids),
            "warehouses": int(warehouse_total),
            "total_units": float(inventory_units),
        },
        "email": {
            "configured_accounts": int(email_accounts),
            "local_folders": email_folder_counts,
            "inbox_live": False,
            "unread_available": False,
        },
        "trends": trends,
        "activity": activities[:15],
        "alerts": alerts,
    }
