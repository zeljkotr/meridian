import hashlib
import json
import xml.etree.ElementTree as ET
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from sqlalchemy import Boolean, Date, DateTime, Float, Integer, Numeric, String, JSON
from sqlalchemy.orm import Session

from app.database import get_db
from app.api.deps import get_current_user
from app.models import (
    User, OfficeRecord, CompanyProfile,
    WorkspaceFinancialSettings, WorkspaceRegionalSettings,
    WorkspaceSystemPreferences, CurrencySettings, CurrencyRate,
    FinancialRecord, FinancialRecordPayment,
    Invoice, InvoicePayment, InvoiceRefund, InvoiceCreditNote,
    InvoiceAdvance, InvoiceAdvanceAllocation, InvoiceAdvanceRefund,
    BankAccount, BankTransaction, BankReconciliation,
    AccountingPeriod,
    TaxJurisdiction, TaxCategory, TaxRate, TaxRule,
    TaxRegistration, TaxTransaction,
    InventoryProduct, InventoryWarehouse, InventoryStockBalance,
    InventoryStockMovement, InventoryStockReservation,
    InventoryWarehouseZone, InventoryWarehouseBin,
    InventoryBinStockBalance, InventorySupplier, InventoryProductSupplier,
    InventoryPurchaseOrder, InventoryPurchaseOrderLine,
    InventoryGoodsReceipt, InventoryGoodsReceiptLine,
    InventoryStockCount, InventoryStockCountLine,
)
from app.services.data_exchange_registry import (
    FORMAT_NAME, FORMAT_VERSION, ROOT_ELEMENT,
    CATEGORIES, EXCLUDED_MODELS, EXCLUDED_OFFICE_KINDS,
    get_category_registry, resolve_category_order,
)

router = APIRouter(prefix="/data-exchange", tags=["Universal XML"])

MODEL_MAP = {
    "CompanyProfile": CompanyProfile,
    "WorkspaceFinancialSettings": WorkspaceFinancialSettings,
    "WorkspaceRegionalSettings": WorkspaceRegionalSettings,
    "WorkspaceSystemPreferences": WorkspaceSystemPreferences,
    "OfficeRecord": OfficeRecord,
    "InventorySupplier": InventorySupplier,
    "InventoryProduct": InventoryProduct,
    "InventoryProductSupplier": InventoryProductSupplier,
    "InventoryWarehouse": InventoryWarehouse,
    "InventoryWarehouseZone": InventoryWarehouseZone,
    "InventoryWarehouseBin": InventoryWarehouseBin,
    "InventoryStockBalance": InventoryStockBalance,
    "InventoryBinStockBalance": InventoryBinStockBalance,
    "InventoryStockMovement": InventoryStockMovement,
    "InventoryStockReservation": InventoryStockReservation,
    "InventoryPurchaseOrder": InventoryPurchaseOrder,
    "InventoryPurchaseOrderLine": InventoryPurchaseOrderLine,
    "InventoryGoodsReceipt": InventoryGoodsReceipt,
    "InventoryGoodsReceiptLine": InventoryGoodsReceiptLine,
    "InventoryStockCount": InventoryStockCount,
    "InventoryStockCountLine": InventoryStockCountLine,
    "FinancialRecord": FinancialRecord,
    "FinancialRecordPayment": FinancialRecordPayment,
    "Invoice": Invoice,
    "InvoicePayment": InvoicePayment,
    "InvoiceRefund": InvoiceRefund,
    "InvoiceCreditNote": InvoiceCreditNote,
    "InvoiceAdvance": InvoiceAdvance,
    "InvoiceAdvanceAllocation": InvoiceAdvanceAllocation,
    "InvoiceAdvanceRefund": InvoiceAdvanceRefund,
    "BankAccount": BankAccount,
    "BankTransaction": BankTransaction,
    "BankReconciliation": BankReconciliation,
    "AccountingPeriod": AccountingPeriod,
    "TaxJurisdiction": TaxJurisdiction,
    "TaxCategory": TaxCategory,
    "TaxRate": TaxRate,
    "TaxRule": TaxRule,
    "TaxRegistration": TaxRegistration,
    "TaxTransaction": TaxTransaction,
    "CurrencySettings": CurrencySettings,
    "CurrencyRate": CurrencyRate,
}

SENSITIVE_FIELDS = {
    "id", "owner_id", "user_id", "created_by", "actor_id",
    "uploaded_by", "reviewed_by", "paid_by", "approved_by",
    "posted_by", "counted_by", "file_path", "stored_filename",
    "import_batch_id",
}

BUSINESS_KEYS = {
    "inventory_products": ("sku",),
    "inventory_suppliers": ("code",),
    "inventory_warehouses": ("code",),
    "inventory_warehouse_zones": ("code",),
    "inventory_warehouse_bins": ("code",),
    "inventory_purchase_orders": ("order_number",),
    "inventory_goods_receipts": ("receipt_number",),
    "inventory_stock_counts": ("count_number",),
    "invoices": ("duplicate_fingerprint",),
    "financial_records": ("record_type", "duplicate_fingerprint"),
    "bank_accounts": ("account_key",),
    "bank_transactions": ("transaction_fingerprint",),
    "bank_reconciliations": ("period_start", "period_end"),
    "tax_jurisdictions": ("code",),
    "tax_categories": ("code",),
    "tax_rates": ("code", "version"),
    "tax_rules": ("name", "version"),
    "currency_rates": ("from_currency", "to_currency", "effective_date"),
}

TABLE_MODELS = {model.__table__.name: model for model in MODEL_MAP.values()}


def _value(value):
    if value is None:
        return None
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _record_key(obj, db, user, memo=None, trail=None):
    """Create a portable key using business fields and parent references."""
    memo = memo if memo is not None else {}
    trail = trail if trail is not None else set()
    identity = (obj.__table__.name, getattr(obj, "id", None))

    if identity in memo:
        return memo[identity]
    if identity in trail:
        raise HTTPException(status_code=422, detail="Circular data reference detected.")

    trail = trail | {identity}
    table = obj.__table__
    references = []

    for column in table.columns:
        if not column.foreign_keys:
            continue
        value = getattr(obj, column.name, None)
        if value is None:
            continue

        fk = next(iter(column.foreign_keys))
        target_table = fk.column.table.name
        target_model = TABLE_MODELS.get(target_table)
        if target_model is None:
            continue

        target = db.get(target_model, value)
        if target is None:
            raise HTTPException(
                status_code=422,
                detail=f"Missing referenced record for {table.name}.{column.name}.",
            )

        target_columns = {c.name for c in target_model.__table__.columns}
        if "owner_id" in target_columns and target.owner_id != user.id:
            raise HTTPException(status_code=403, detail="Cross-owner reference blocked.")
        if target_model is Invoice and target.uploaded_by != user.id:
            raise HTTPException(status_code=403, detail="Cross-owner invoice reference blocked.")

        references.append((
            column.name,
            target_table,
            _record_key(target, db, user, memo, trail),
        ))

    key_values = []
    for field in BUSINESS_KEYS.get(table.name, ()):
        value = getattr(obj, field, None)
        if value in (None, ""):
            key_values = []
            break
        key_values.append((field, _value(value)))

    canonical = {
        "entity": table.name,
        "business": key_values,
        "references": sorted(references),
    }

    if not key_values:
        fields = {}
        for column in table.columns:
            name = column.name
            if name in SENSITIVE_FIELDS or name.endswith("_id") or column.foreign_keys:
                continue
            value = getattr(obj, name, None)
            if value is not None:
                fields[name] = _value(value)
        canonical["fields"] = fields

    encoded = json.dumps(
        canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    key = "key:" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    memo[identity] = key
    return key



def _validate_xml_field_value(column, value, entity):
    """Validate XML text against the mapped SQLAlchemy column type."""
    name = column.name
    if value is None:
        if not column.nullable:
            raise HTTPException(
                status_code=422,
                detail=f"Field '{name}' cannot be empty in {entity}.",
            )
        return

    if not isinstance(value, str):
        raise HTTPException(status_code=422, detail=f"Invalid XML value for {entity}.{name}.")

    if not column.nullable and value == "":
        raise HTTPException(
            status_code=422,
            detail=f"Field '{name}' cannot be empty in {entity}.",
        )

    if isinstance(column.type, Boolean):
        if value.strip().lower() not in {"true", "false", "1", "0"}:
            raise HTTPException(status_code=422, detail=f"Invalid Boolean value for {entity}.{name}.")

    elif isinstance(column.type, Integer):
        try:
            int(value)
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail=f"Invalid integer for {entity}.{name}.")

    elif isinstance(column.type, (Numeric, Float)):
        try:
            number = Decimal(value)
            if not number.is_finite():
                raise InvalidOperation
        except (InvalidOperation, ValueError):
            raise HTTPException(status_code=422, detail=f"Invalid numeric value for {entity}.{name}.")

    elif isinstance(column.type, DateTime):
        try:
            datetime.fromisoformat(value)
        except ValueError:
            raise HTTPException(status_code=422, detail=f"Invalid datetime for {entity}.{name}.")

    elif isinstance(column.type, Date):
        try:
            date.fromisoformat(value)
        except ValueError:
            raise HTTPException(status_code=422, detail=f"Invalid date for {entity}.{name}.")

    elif isinstance(column.type, JSON):
        try:
            json.loads(value)
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail=f"Invalid JSON value for {entity}.{name}.")

    elif isinstance(column.type, String):
        max_length = getattr(column.type, "length", None)
        if max_length and len(value) > max_length:
            raise HTTPException(
                status_code=422,
                detail=f"Field '{name}' exceeds {max_length} characters in {entity}.",
            )


def _query_category(db, user, category):
    result = []
    for model_name in CATEGORIES[category]["models"]:
        model = MODEL_MAP.get(model_name)
        if model is None:
            raise HTTPException(
                status_code=500,
                detail=f"Data exchange model is not registered: {model_name}",
            )

        query = db.query(model)
        columns = {column.name for column in model.__table__.columns}

        if "owner_id" in columns:
            query = query.filter(model.owner_id == user.id)
        elif model is Invoice:
            query = query.filter(model.uploaded_by == user.id)
        elif "created_by" in columns:
            query = query.filter(model.created_by == user.id)

        if model is OfficeRecord:
            query = query.filter(
                OfficeRecord.kind == CATEGORIES[category]["kind"]
            )

        rows = query.order_by(model.id).all() if "id" in columns else query.all()
        result.extend(rows)

    return result


def _serialize_record(parent, obj, db, user, memo):
    node = ET.SubElement(
        parent,
        "record",
        {
            "entity": obj.__table__.name,
            "key": _record_key(obj, db, user, memo),
        },
    )

    for column in obj.__table__.columns:
        name = column.name
        if name in SENSITIVE_FIELDS or name.endswith("_id") or column.foreign_keys:
            continue
        value = getattr(obj, name, None)
        if value is None:
            continue
        field = ET.SubElement(node, "field", {"name": name})
        field.text = _value(value)

    for column in obj.__table__.columns:
        if not column.foreign_keys:
            continue
        value = getattr(obj, column.name, None)
        if value is None:
            continue

        fk = next(iter(column.foreign_keys))
        target_table = fk.column.table.name
        target_model = TABLE_MODELS.get(target_table)
        if target_model is None:
            continue

        target = db.get(target_model, value)
        if target is None:
            raise HTTPException(
                status_code=422,
                detail=f"Missing referenced record for {obj.__table__.name}.{column.name}.",
            )

        ET.SubElement(
            node,
            "reference",
            {
                "field": column.name,
                "entity": target_table,
                "key": _record_key(target, db, user, memo),
            },
        )

    return node


@router.get("/categories")
def list_exchange_categories(
    user: User = Depends(get_current_user),
):
    return {
        "format": FORMAT_NAME,
        "version": FORMAT_VERSION,
        "categories": get_category_registry(),
    }


@router.get("/export/xml")
def export_universal_xml(
    category: list[str] = Query(...),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    try:
        ordered = resolve_category_order(category)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    root = ET.Element(
        ROOT_ELEMENT,
        {"format": FORMAT_NAME, "version": FORMAT_VERSION},
    )
    metadata = ET.SubElement(root, "metadata")
    ET.SubElement(metadata, "exported-at").text = datetime.utcnow().isoformat()
    ET.SubElement(metadata, "category-count").text = str(len(ordered))
    ET.SubElement(metadata, "application").text = "MERIDIAN"

    categories_node = ET.SubElement(root, "categories")

    for category_name in ordered:
        if CATEGORIES[category_name].get("shared") and not getattr(user, "is_superuser", False):
            raise HTTPException(
                status_code=403,
                detail=f"Export of shared category '{category_name}' requires administrator access.",
            )

        category_node = ET.SubElement(
            categories_node,
            "category",
            {"name": category_name},
        )
        records = _query_category(db, user, category_name)
        seen_keys = set()
        memo = {}

        for record in records:
            key = _record_key(record, db, user, memo)
            identity = (record.__table__.name, key)
            if identity in seen_keys:
                raise HTTPException(
                    status_code=422,
                    detail=f"Ambiguous business identity detected in {record.__table__.name}; export stopped safely.",
                )
            seen_keys.add(identity)
            _serialize_record(category_node, record, db, user, memo)

    ET.indent(root, space="  ")
    payload = ET.tostring(
        root,
        encoding="utf-8",
        xml_declaration=True,
    )

    return Response(
        content=payload,
        media_type="application/xml",
        headers={
            "Content-Disposition": 'attachment; filename="meridian-universal.xml"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/import/xml/preview")
async def preview_universal_xml_import(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Validate a Universal XML package without writing to the database."""
    payload = await request.body()
    max_bytes = 20 * 1024 * 1024

    if not payload:
        raise HTTPException(status_code=400, detail="XML file is empty.")
    if len(payload) > max_bytes:
        raise HTTPException(status_code=413, detail="XML file exceeds the 20 MB limit.")

    upper_payload = payload.upper()
    if b"<!DOCTYPE" in upper_payload or b"<!ENTITY" in upper_payload:
        raise HTTPException(status_code=400, detail="DOCTYPE and ENTITY declarations are not allowed.")

    digest = hashlib.sha256(payload).hexdigest()

    try:
        root = ET.fromstring(payload)
    except ET.ParseError as exc:
        raise HTTPException(status_code=422, detail=f"Invalid XML: {exc}") from exc

    if root.tag != ROOT_ELEMENT:
        raise HTTPException(status_code=422, detail="Unsupported XML root element.")
    if root.get("format") != FORMAT_NAME or root.get("version") != FORMAT_VERSION:
        raise HTTPException(status_code=422, detail="Unsupported Universal XML format or version.")

    category_nodes = root.find("categories")
    if category_nodes is None or not list(category_nodes):
        raise HTTPException(status_code=422, detail="XML contains no data categories.")

    selected = []
    for category_node in category_nodes:
        if category_node.tag != "category":
            raise HTTPException(status_code=422, detail="Unexpected element inside categories.")
        name = category_node.get("name")
        if not name or name not in CATEGORIES:
            raise HTTPException(status_code=422, detail=f"Unknown category: {name!r}")
        if name in selected:
            raise HTTPException(status_code=422, detail=f"Duplicate category: {name}")
        selected.append(name)

    try:
        ordered = resolve_category_order(selected)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if set(ordered) != set(selected):
        missing = sorted(set(ordered) - set(selected))
        raise HTTPException(
            status_code=422,
            detail="Required dependency categories are missing: " + ", ".join(missing),
        )

    allowed_by_category = {}
    for category_name in selected:
        if CATEGORIES[category_name].get("shared") and not getattr(user, "is_superuser", False):
            raise HTTPException(
                status_code=403,
                detail=f"Import of shared category '{category_name}' requires administrator access.",
            )
        allowed_by_category[category_name] = {
            MODEL_MAP[name].__table__.name
            for name in CATEGORIES[category_name]["models"]
            if name in MODEL_MAP and name not in EXCLUDED_MODELS
        }

    records_by_entity_key = {}
    category_counts = {}
    file_duplicates = []
    existing_duplicates = []
    total_records = 0

    for category_node in category_nodes:
        category_name = category_node.get("name")
        allowed_entities = allowed_by_category[category_name]
        category_count = 0

        for record_node in category_node:
            if record_node.tag != "record":
                raise HTTPException(status_code=422, detail="Unexpected element inside category.")

            entity = record_node.get("entity")
            key = record_node.get("key")
            if not entity or entity not in allowed_entities:
                raise HTTPException(
                    status_code=422,
                    detail=f"Entity '{entity}' is not permitted in category '{category_name}'.",
                )
            if not key or len(key) > 256:
                raise HTTPException(status_code=422, detail=f"Invalid record key for {entity}.")

            model = TABLE_MODELS.get(entity)
            if model is None or model.__name__ in EXCLUDED_MODELS:
                raise HTTPException(status_code=422, detail=f"Excluded or unknown entity: {entity}.")

            identity = (entity, key)
            if identity in records_by_entity_key:
                file_duplicates.append({"entity": entity, "key": key})
            else:
                records_by_entity_key[identity] = record_node

            allowed_fields = {
                column.name: column
                for column in model.__table__.columns
                if column.name not in SENSITIVE_FIELDS
                and not column.name.endswith("_id")
                and not column.foreign_keys
            }
            seen_fields = set()
            seen_references = set()

            for child in record_node:
                if child.tag == "field":
                    field_name = child.get("name")
                    if field_name not in allowed_fields:
                        raise HTTPException(
                            status_code=422,
                            detail=f"Field '{field_name}' is not importable for {entity}.",
                        )
                    if field_name in seen_fields:
                        raise HTTPException(
                            status_code=422,
                            detail=f"Duplicate field '{field_name}' in {entity}.",
                        )
                    _validate_xml_field_value(
                        allowed_fields[field_name],
                        child.text,
                        entity,
                    )
                    seen_fields.add(field_name)

                elif child.tag == "reference":
                    field_name = child.get("field")
                    target_entity = child.get("entity")
                    target_key = child.get("key")
                    column = next(
                        (c for c in model.__table__.columns if c.name == field_name),
                        None,
                    )
                    if (
                        column is None
                        or not column.foreign_keys
                        or field_name in seen_references
                    ):
                        raise HTTPException(
                            status_code=422,
                            detail=f"Invalid reference field '{field_name}' in {entity}.",
                        )
                    fk = next(iter(column.foreign_keys))
                    if fk.column.table.name != target_entity:
                        raise HTTPException(
                            status_code=422,
                            detail=f"Reference target mismatch for {entity}.{field_name}.",
                        )
                    if not target_key:
                        raise HTTPException(status_code=422, detail="Reference key is missing.")
                    seen_references.add(field_name)

                else:
                    raise HTTPException(
                        status_code=422,
                        detail=f"Unsupported XML element '{child.tag}' in {entity}.",
                    )

            for column in model.__table__.columns:
                if (
                    column.primary_key
                    or column.name in SENSITIVE_FIELDS
                    or column.name.endswith("_id") and not column.foreign_keys
                    or column.nullable
                    or column.default is not None
                    or column.server_default is not None
                ):
                    continue

                if column.foreign_keys:
                    if column.name not in seen_references:
                        raise HTTPException(
                            status_code=422,
                            detail=f"Required reference '{column.name}' is missing in {entity}.",
                        )
                elif column.name not in seen_fields:
                    raise HTTPException(
                        status_code=422,
                        detail=f"Required field '{column.name}' is missing in {entity}.",
                    )

            category_count += 1
            total_records += 1

        category_counts[category_name] = category_count

    for record_node in records_by_entity_key.values():
        entity = record_node.get("entity")
        model = TABLE_MODELS[entity]

        for reference in record_node.findall("reference"):
            target_entity = reference.get("entity")
            target_key = reference.get("key")
            target = (target_entity, target_key)

            if target in records_by_entity_key:
                continue

            target_model = TABLE_MODELS.get(target_entity)
            if target_model is None or target_model.__name__ in EXCLUDED_MODELS:
                raise HTTPException(
                    status_code=422,
                    detail=(
                        f"Unresolved XML reference: {entity}.{reference.get('field')} "
                        f"points to {target_entity}."
                    ),
                )

            candidate_categories = [
                category_name
                for category_name in selected
                if target_model.__name__ in CATEGORIES[category_name]["models"]
            ]

            if not candidate_categories:
                raise HTTPException(
                    status_code=422,
                    detail=(
                        f"Referenced entity '{target_entity}' is not permitted "
                        f"in the selected import categories."
                    ),
                )

            matching_records = []
            reference_memo = {}

            for category_name in candidate_categories:
                for existing_obj in _query_category(db, user, category_name):
                    existing_key = _record_key(
                        existing_obj, db, user, reference_memo
                    )
                    if existing_key == target_key:
                        matching_records.append(existing_obj)

            if len(matching_records) != 1:
                reason = (
                    "was not found for the current user"
                    if not matching_records
                    else "is ambiguous for the current user"
                )
                raise HTTPException(
                    status_code=422,
                    detail=(
                        f"Unresolved XML reference: {entity}.{reference.get('field')} "
                        f"points to {target_entity}, which {reason}."
                    ),
                )

    if file_duplicates:
        return {
            "valid": False,
            "format": FORMAT_NAME,
            "version": FORMAT_VERSION,
            "sha256": digest,
            "total_records": total_records,
            "categories": category_counts,
            "duplicates_in_file": file_duplicates,
            "already_exists": [],
            "errors": ["The XML package contains duplicate record keys."],
        }

    for category_name in selected:
        records = _query_category(db, user, category_name)
        existing_keys = set()
        memo = {}
        for obj in records:
            existing_keys.add((obj.__table__.name, _record_key(obj, db, user, memo)))

        for entity, key in records_by_entity_key:
            if entity in allowed_by_category[category_name] and (entity, key) in existing_keys:
                existing_duplicates.append({"entity": entity, "key": key})

    return {
        "valid": True,
        "format": FORMAT_NAME,
        "version": FORMAT_VERSION,
        "sha256": digest,
        "total_records": total_records,
        "categories": category_counts,
        "duplicates_in_file": [],
        "already_exists": existing_duplicates,
        "errors": [],
        "message": "Preview only. No database records were created or changed.",
    }
