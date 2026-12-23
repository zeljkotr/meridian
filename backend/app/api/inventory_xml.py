import hashlib
import io
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import Response
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db
from app.api.deps import get_current_user
from app.models.inventory import (
    InventoryProduct, InventoryWarehouse, InventoryStockBalance,
    InventoryStockMovement, InventoryWarehouseZone, InventoryWarehouseBin,
    InventoryBinStockBalance,
)
from app.models.supplier import InventorySupplier, InventoryProductSupplier


router = APIRouter(prefix="/inventory", tags=["Inventory XML"])

MAX_XML_SIZE = 10 * 1024 * 1024
MAX_XML_ELEMENTS = 250000
WHOLE_UNITS = {"pcs", "piece", "pieces", "unit"}


def _decimal(value, field, minimum=Decimal("0")):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"Invalid decimal value: {field}")
    if not result.is_finite() or result < minimum:
        raise ValueError(f"Invalid value for {field}")
    return result


def _text(node, name, default=None):
    child = node.find(name)
    if child is None:
        return default
    return (child.text or "").strip()


def _bool(value, field):
    if value not in ("true", "false"):
        raise ValueError(f"Invalid boolean value: {field}")
    return value == "true"


def _parse_xml(raw):
    if not raw or len(raw) > MAX_XML_SIZE:
        raise ValueError("XML file is empty or exceeds the 10 MB limit.")
    upper = raw.upper()
    if b"<!DOCTYPE" in upper or b"<!ENTITY" in upper:
        raise ValueError("DOCTYPE and ENTITY declarations are not permitted.")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise ValueError(f"Invalid XML: {exc}") from exc

    if root.tag != "meridian-inventory" or root.get("version") != "1.0":
        raise ValueError("Unsupported XML format. Expected meridian-inventory version 1.0.")

    if sum(1 for _ in root.iter()) > MAX_XML_ELEMENTS:
        raise ValueError("XML contains too many elements.")

    required = (
        "metadata", "suppliers", "products", "product-suppliers",
        "warehouses", "opening-stock",
    )
    if any(root.find(name) is None for name in required):
        raise ValueError("XML is missing one or more required sections.")

    return root


def _validate(root, db, owner_id):
    errors = []
    duplicates = []
    sections = {
        name: root.find(name)
        for name in (
            "suppliers", "products", "product-suppliers",
            "warehouses", "opening-stock",
        )
    }

    suppliers = {}
    products = {}
    warehouses = {}
    zones = {}
    bins = {}

    def unique(mapping, key, label):
        if not key:
            errors.append(f"{label}: code/SKU is required.")
            return False
        if key in mapping:
            errors.append(f"{label}: duplicate value '{key}' in XML.")
            return False
        return True

    for node in sections["suppliers"].findall("supplier"):
        code = (node.get("code") or "").strip().upper()
        if unique(suppliers, code, "Supplier"):
            suppliers[code] = node
        if not _text(node, "name"):
            errors.append(f"Supplier {code}: name is required.")
        try:
            if int(_text(node, "payment-term-days", "0")) < 0:
                raise ValueError()
        except ValueError:
            errors.append(f"Supplier {code}: invalid payment-term-days.")

    for node in sections["products"].findall("product"):
        sku = (node.get("sku") or "").strip().upper()
        if unique(products, sku, "Product"):
            products[sku] = node
        if not _text(node, "name") or not _text(node, "unit"):
            errors.append(f"Product {sku}: name and unit are required.")
        try:
            _decimal(_text(node, "unit-cost"), "unit-cost")
            _decimal(_text(node, "reorder-level"), "reorder-level")
            _bool(_text(node, "active"), "active")
        except ValueError as exc:
            errors.append(f"Product {sku}: {exc}")

    for node in sections["warehouses"].findall("warehouse"):
        code = (node.get("code") or "").strip().upper()
        if unique(warehouses, code, "Warehouse"):
            warehouses[code] = node
        zone_codes = set()
        for zone in node.findall("./zones/zone"):
            zcode = (zone.get("code") or "").strip().upper()
            if not zcode or zcode in zone_codes:
                errors.append(f"Warehouse {code}: missing or duplicate zone code {zcode}.")
            zone_codes.add(zcode)
            bin_codes = set()
            for bin_node in zone.findall("./bins/bin"):
                bcode = (bin_node.get("code") or "").strip().upper()
                if not bcode or bcode in bin_codes:
                    errors.append(f"Zone {zcode}: missing or duplicate bin code {bcode}.")
                bin_codes.add(bcode)

    relation_keys = set()
    for node in sections["product-suppliers"].findall("product-supplier"):
        sku = (node.get("sku") or "").strip().upper()
        supplier_code = (node.get("supplier-code") or "").strip().upper()
        key = (sku, supplier_code)
        if key in relation_keys:
            errors.append(f"Duplicate product-supplier relation: {sku}/{supplier_code}.")
        relation_keys.add(key)
        if sku not in products and not db.query(InventoryProduct.id).filter(
            InventoryProduct.owner_id == owner_id,
            InventoryProduct.sku == sku,
        ).first():
            errors.append(f"Product supplier relation references unknown SKU: {sku}.")
        if supplier_code not in suppliers and not db.query(InventorySupplier.id).filter(
            InventorySupplier.owner_id == owner_id,
            InventorySupplier.code == supplier_code,
        ).first():
            errors.append(f"Product supplier relation references unknown supplier: {supplier_code}.")
        try:
            _decimal(_text(node, "unit-cost"), "unit-cost")
            _decimal(_text(node, "moq"), "moq")
            if int(_text(node, "lead-time-days", "0")) < 0:
                raise ValueError()
            _bool(_text(node, "preferred"), "preferred")
        except ValueError as exc:
            errors.append(f"Relation {sku}/{supplier_code}: {exc}")

    stock_keys = set()
    for node in sections["opening-stock"].findall("stock"):
        sku = (node.get("sku") or "").strip().upper()
        wh_code = (node.get("warehouse-code") or "").strip().upper()
        zone_code = (node.get("zone-code") or "").strip().upper()
        bin_code = (node.get("bin-code") or "").strip().upper()
        key = (sku, wh_code, zone_code, bin_code)
        if key in stock_keys:
            errors.append(f"Duplicate opening-stock entry: {key}.")
        stock_keys.add(key)

        if sku not in products and not db.query(InventoryProduct.id).filter(
            InventoryProduct.owner_id == owner_id,
            InventoryProduct.sku == sku,
        ).first():
            errors.append(f"Opening stock references unknown SKU: {sku}.")
        warehouse_row = db.query(InventoryWarehouse).filter(
            InventoryWarehouse.owner_id == owner_id,
            InventoryWarehouse.code == wh_code,
        ).first()
        if wh_code not in warehouses and warehouse_row is None:
            errors.append(f"Opening stock references unknown warehouse: {wh_code}.")

        if bool(zone_code) != bool(bin_code):
            errors.append(
                f"Opening stock {sku}/{wh_code}: zone-code and bin-code must be provided together."
            )
        elif zone_code and bin_code:
            xml_warehouse = warehouses.get(wh_code)
            xml_zone = None
            if xml_warehouse is not None:
                xml_zone = next((
                    item for item in xml_warehouse.findall("./zones/zone")
                    if (item.get("code") or "").strip().upper() == zone_code
                ), None)

            db_zone = None
            if warehouse_row is not None:
                db_zone = db.query(InventoryWarehouseZone).filter(
                    InventoryWarehouseZone.owner_id == owner_id,
                    InventoryWarehouseZone.warehouse_id == warehouse_row.id,
                    InventoryWarehouseZone.code == zone_code,
                ).first()

            if xml_zone is None and db_zone is None:
                errors.append(
                    f"Opening stock {sku}/{wh_code}: unknown zone '{zone_code}'."
                )
            else:
                xml_bin_exists = bool(
                    xml_zone is not None and any(
                        (item.get("code") or "").strip().upper() == bin_code
                        for item in xml_zone.findall("./bins/bin")
                    )
                )
                db_bin_exists = False
                if db_zone is not None:
                    db_bin_exists = db.query(InventoryWarehouseBin.id).filter(
                        InventoryWarehouseBin.owner_id == owner_id,
                        InventoryWarehouseBin.warehouse_id == warehouse_row.id,
                        InventoryWarehouseBin.zone_id == db_zone.id,
                        InventoryWarehouseBin.code == bin_code,
                    ).first() is not None

                if not xml_bin_exists and not db_bin_exists:
                    errors.append(
                        f"Opening stock {sku}/{wh_code}: bin '{bin_code}' does not exist in zone '{zone_code}'."
                    )

        try:
            quantity = _decimal(_text(node, "quantity"), "quantity")
            product_node = products.get(sku)
            if product_node is not None:
                unit = (_text(product_node, "unit", "")).lower()
                if unit in WHOLE_UNITS and quantity != quantity.to_integral_value():
                    raise ValueError(f"SKU {sku} requires whole-number quantities.")
        except ValueError as exc:
            errors.append(str(exc))

    for code in suppliers:
        if db.query(InventorySupplier.id).filter(
            InventorySupplier.owner_id == owner_id,
            InventorySupplier.code == code,
        ).first():
            duplicates.append(f"Supplier {code} already exists; skipped.")

    for sku in products:
        if db.query(InventoryProduct.id).filter(
            InventoryProduct.owner_id == owner_id,
            InventoryProduct.sku == sku,
        ).first():
            duplicates.append(f"Product {sku} already exists; skipped.")

    for code in warehouses:
        if db.query(InventoryWarehouse.id).filter(
            InventoryWarehouse.owner_id == owner_id,
            InventoryWarehouse.code == code,
        ).first():
            duplicates.append(f"Warehouse {code} already exists; skipped.")

    return errors, duplicates


def _tag(parent, name, value=None):
    child = ET.SubElement(parent, name)
    if value is not None:
        child.text = str(value)
    return child


@router.get("/export/xml")
def export_inventory_xml(
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    owner_id = user.id
    root = ET.Element("meridian-inventory", {"version": "1.0"})
    metadata = ET.SubElement(root, "metadata")
    _tag(metadata, "source", "MERIDIAN")
    _tag(metadata, "description", "MERIDIAN Inventory data export")
    _tag(metadata, "created-at", datetime.now(timezone.utc).isoformat())

    suppliers_el = ET.SubElement(root, "suppliers")
    suppliers = db.query(InventorySupplier).filter(
        InventorySupplier.owner_id == owner_id
    ).order_by(InventorySupplier.code).all()
    for item in suppliers:
        if not item.code:
            continue
        node = ET.SubElement(suppliers_el, "supplier", {"code": item.code})
        for field, xml_name in (
            ("name", "name"), ("contact_person", "contact-person"),
            ("email", "email"), ("phone", "phone"), ("website", "website"),
            ("tax_id", "tax-id"), ("address", "address"), ("city", "city"),
            ("country", "country"), ("payment_terms_days", "payment-term-days"),
            ("notes", "notes"),
        ):
            value = getattr(item, field)
            if value is not None:
                _tag(node, xml_name, value)

    products_el = ET.SubElement(root, "products")
    products = db.query(InventoryProduct).filter(
        InventoryProduct.owner_id == owner_id
    ).order_by(InventoryProduct.sku).all()
    for item in products:
        node = ET.SubElement(products_el, "product", {"sku": item.sku})
        for name, value in (
            ("name", item.name), ("category", item.category),
            ("description", item.description), ("unit", item.unit),
            ("unit-cost", item.unit_cost), ("currency", "RSD"),
            ("reorder-level", item.reorder_level),
            ("active", str(bool(item.is_active)).lower()),
        ):
            if value is not None:
                _tag(node, name, value)

    relations_el = ET.SubElement(root, "product-suppliers")
    relations = db.query(InventoryProductSupplier, InventoryProduct, InventorySupplier).join(
        InventoryProduct, InventoryProduct.id == InventoryProductSupplier.product_id
    ).join(
        InventorySupplier, InventorySupplier.id == InventoryProductSupplier.supplier_id
    ).filter(
        InventoryProductSupplier.owner_id == owner_id,
        InventoryProduct.owner_id == owner_id,
        InventorySupplier.owner_id == owner_id,
        InventorySupplier.code.isnot(None),
    ).all()
    for relation, product, supplier in relations:
        node = ET.SubElement(relations_el, "product-supplier", {
            "sku": product.sku, "supplier-code": supplier.code,
        })
        for name, value in (
            ("supplier-sku", relation.supplier_sku),
            ("unit-cost", relation.purchase_price or 0),
            ("currency", relation.currency or "RSD"),
            ("moq", relation.minimum_order_quantity or 0),
            ("lead-time-days", relation.lead_time_days or 0),
            ("preferred", str(bool(relation.is_preferred)).lower()),
            ("active", str(bool(supplier.is_active)).lower()),
        ):
            if value is not None:
                _tag(node, name, value)

    warehouses_el = ET.SubElement(root, "warehouses")
    warehouses = db.query(InventoryWarehouse).filter(
        InventoryWarehouse.owner_id == owner_id
    ).order_by(InventoryWarehouse.code).all()
    warehouse_codes = {}
    for warehouse in warehouses:
        warehouse_codes[warehouse.id] = warehouse.code
        node = ET.SubElement(warehouses_el, "warehouse", {
            "code": warehouse.code, "name": warehouse.name,
        })
        if warehouse.location:
            _tag(node, "location", warehouse.location)
        zones_el = ET.SubElement(node, "zones")
        zones = db.query(InventoryWarehouseZone).filter(
            InventoryWarehouseZone.owner_id == owner_id,
            InventoryWarehouseZone.warehouse_id == warehouse.id,
        ).order_by(InventoryWarehouseZone.code).all()
        for zone in zones:
            zone_el = ET.SubElement(zones_el, "zone", {
                "code": zone.code, "name": zone.name,
            })
            bins_el = ET.SubElement(zone_el, "bins")
            bin_rows = db.query(InventoryWarehouseBin).filter(
                InventoryWarehouseBin.owner_id == owner_id,
                InventoryWarehouseBin.zone_id == zone.id,
            ).order_by(InventoryWarehouseBin.code).all()
            for bin_item in bin_rows:
                ET.SubElement(bins_el, "bin", {
                    "code": bin_item.code, "name": bin_item.name,
                })

    stock_el = ET.SubElement(root, "opening-stock")
    stock_rows = db.query(
        InventoryBinStockBalance, InventoryProduct, InventoryWarehouseBin,
        InventoryWarehouseZone, InventoryWarehouse,
    ).join(
        InventoryProduct, InventoryProduct.id == InventoryBinStockBalance.product_id
    ).join(
        InventoryWarehouseBin, InventoryWarehouseBin.id == InventoryBinStockBalance.bin_id
    ).join(
        InventoryWarehouseZone, InventoryWarehouseZone.id == InventoryWarehouseBin.zone_id
    ).join(
        InventoryWarehouse, InventoryWarehouse.id == InventoryWarehouseBin.warehouse_id
    ).filter(
        InventoryBinStockBalance.owner_id == owner_id,
        InventoryProduct.owner_id == owner_id,
        InventoryWarehouseBin.owner_id == owner_id,
        InventoryWarehouseZone.owner_id == owner_id,
        InventoryWarehouse.owner_id == owner_id,
        InventoryBinStockBalance.quantity > 0,
    ).all()
    for balance, product, bin_item, zone, warehouse in stock_rows:
        node = ET.SubElement(stock_el, "stock", {
            "sku": product.sku,
            "warehouse-code": warehouse.code,
            "zone-code": zone.code,
            "bin-code": bin_item.code,
        })
        _tag(node, "quantity", balance.quantity)

    ET.indent(root, space="  ")
    payload = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    return Response(
        content=payload,
        media_type="application/xml",
        headers={"Content-Disposition": 'attachment; filename="meridian-inventory.xml"'},
    )


@router.post("/import/xml/preview")
async def preview_inventory_xml(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    raw = await file.read(MAX_XML_SIZE + 1)
    try:
        root = _parse_xml(raw)
        errors, duplicates = _validate(root, db, user.id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    counts = {
        name: len(root.find(name))
        for name in (
            "suppliers", "products", "product-suppliers",
            "warehouses", "opening-stock",
        )
    }
    return {
        "valid": not errors,
        "format": "MERIDIAN-INVENTORY-1.0",
        "sha256": hashlib.sha256(raw).hexdigest(),
        "counts": counts,
        "errors": errors,
        "duplicates": duplicates,
        "message": "Review the preview. Confirm using the same XML file and SHA-256 value.",
    }


@router.post("/import/xml/confirm")
async def confirm_inventory_xml(
    expected_sha256: str,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    raw = await file.read(MAX_XML_SIZE + 1)
    digest = hashlib.sha256(raw).hexdigest()
    if digest != expected_sha256:
        raise HTTPException(status_code=409, detail="XML content differs from the preview.")

    try:
        root = _parse_xml(raw)
        errors, _ = _validate(root, db, user.id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    if errors:
        raise HTTPException(status_code=422, detail={"validation_errors": errors})

    owner_id = user.id
    created = {"suppliers": 0, "products": 0, "relations": 0,
               "warehouses": 0, "zones": 0, "bins": 0, "stock": 0,
               "movements": 0}
    skipped = []

    try:
        supplier_map = {
            item.code: item for item in db.query(InventorySupplier).filter(
                InventorySupplier.owner_id == owner_id
            ).all() if item.code
        }
        product_map = {
            item.sku: item for item in db.query(InventoryProduct).filter(
                InventoryProduct.owner_id == owner_id
            ).all()
        }
        warehouse_map = {
            item.code: item for item in db.query(InventoryWarehouse).filter(
                InventoryWarehouse.owner_id == owner_id
            ).all()
        }

        for node in root.findall("./suppliers/supplier"):
            code = node.get("code").strip().upper()
            if code in supplier_map:
                skipped.append(f"Supplier {code}")
                continue
            item = InventorySupplier(
                owner_id=owner_id, code=code, name=_text(node, "name"),
                contact_person=_text(node, "contact-person"),
                email=_text(node, "email"), phone=_text(node, "phone"),
                website=_text(node, "website"), tax_id=_text(node, "tax-id"),
                address=_text(node, "address"), city=_text(node, "city"),
                country=_text(node, "country"),
                payment_terms_days=int(_text(node, "payment-term-days", "0")),
                notes=_text(node, "notes"),
            )
            db.add(item)
            db.flush()
            supplier_map[code] = item
            created["suppliers"] += 1

        for node in root.findall("./products/product"):
            sku = node.get("sku").strip().upper()
            if sku in product_map:
                skipped.append(f"Product {sku}")
                continue
            item = InventoryProduct(
                owner_id=owner_id, sku=sku, name=_text(node, "name"),
                category=_text(node, "category"),
                description=_text(node, "description"),
                unit=_text(node, "unit"),
                unit_cost=_decimal(_text(node, "unit-cost"), "unit-cost"),
                reorder_level=_decimal(_text(node, "reorder-level"), "reorder-level"),
                is_active=_bool(_text(node, "active"), "active"),
            )
            db.add(item)
            db.flush()
            product_map[sku] = item
            created["products"] += 1

        for node in root.findall("./warehouses/warehouse"):
            code = node.get("code").strip().upper()
            if code in warehouse_map:
                skipped.append(f"Warehouse {code}")
                continue
            item = InventoryWarehouse(
                owner_id=owner_id, code=code, name=node.get("name").strip(),
                location=_text(node, "location"),
            )
            db.add(item)
            db.flush()
            warehouse_map[code] = item
            created["warehouses"] += 1

        zone_map = {}
        bin_map = {}
        for node in root.findall("./warehouses/warehouse"):
            warehouse = warehouse_map[node.get("code").strip().upper()]
            for zone_node in node.findall("./zones/zone"):
                zcode = zone_node.get("code").strip().upper()
                zone = db.query(InventoryWarehouseZone).filter(
                    InventoryWarehouseZone.owner_id == owner_id,
                    InventoryWarehouseZone.warehouse_id == warehouse.id,
                    InventoryWarehouseZone.code == zcode,
                ).first()
                if zone is None:
                    zone = InventoryWarehouseZone(
                        owner_id=owner_id, warehouse_id=warehouse.id,
                        code=zcode, name=zone_node.get("name").strip(),
                    )
                    db.add(zone)
                    db.flush()
                    created["zones"] += 1
                zone_map[(warehouse.id, zcode)] = zone
                for bin_node in zone_node.findall("./bins/bin"):
                    bcode = bin_node.get("code").strip().upper()
                    bin_item = db.query(InventoryWarehouseBin).filter(
                        InventoryWarehouseBin.owner_id == owner_id,
                        InventoryWarehouseBin.zone_id == zone.id,
                        InventoryWarehouseBin.code == bcode,
                    ).first()
                    if bin_item is None:
                        bin_item = InventoryWarehouseBin(
                            owner_id=owner_id, warehouse_id=warehouse.id,
                            zone_id=zone.id, code=bcode,
                            name=(bin_node.get("name") or bcode).strip(),
                        )
                        db.add(bin_item)
                        db.flush()
                        created["bins"] += 1
                    bin_map[(warehouse.id, zcode, bcode)] = bin_item

        for node in root.findall("./product-suppliers/product-supplier"):
            sku = node.get("sku").strip().upper()
            supplier_code = node.get("supplier-code").strip().upper()
            product = product_map.get(sku)
            supplier = supplier_map.get(supplier_code)
            if product is None or supplier is None:
                continue
            exists = db.query(InventoryProductSupplier.id).filter(
                InventoryProductSupplier.owner_id == owner_id,
                InventoryProductSupplier.product_id == product.id,
                InventoryProductSupplier.supplier_id == supplier.id,
            ).first()
            if exists:
                skipped.append(f"Product-supplier {sku}/{supplier_code}")
                continue
            relation = InventoryProductSupplier(
                owner_id=owner_id, product_id=product.id, supplier_id=supplier.id,
                supplier_sku=_text(node, "supplier-sku"),
                purchase_price=_decimal(_text(node, "unit-cost"), "unit-cost"),
                currency=_text(node, "currency", "RSD").upper(),
                minimum_order_quantity=_decimal(_text(node, "moq"), "moq"),
                lead_time_days=int(_text(node, "lead-time-days", "0")),
                is_preferred=_bool(_text(node, "preferred"), "preferred"),
                notes=None,
            )
            if relation.is_preferred:
                current = db.query(InventoryProductSupplier).filter(
                    InventoryProductSupplier.owner_id == owner_id,
                    InventoryProductSupplier.product_id == product.id,
                    InventoryProductSupplier.is_preferred.is_(True),
                ).first()
                if current:
                    relation.is_preferred = False
                    skipped.append(f"Preferred flag omitted for {sku}/{supplier_code}; another preferred supplier exists.")
            db.add(relation)
            created["relations"] += 1

        for node in root.findall("./opening-stock/stock"):
            sku = node.get("sku").strip().upper()
            warehouse_code = node.get("warehouse-code").strip().upper()
            zone_code = (node.get("zone-code") or "").strip().upper()
            bin_code = (node.get("bin-code") or "").strip().upper()
            product = product_map[sku]
            warehouse = warehouse_map[warehouse_code]

            bin_item = None
            if zone_code and bin_code:
                bin_item = bin_map.get((warehouse.id, zone_code, bin_code))

                if bin_item is None:
                    existing_zone = db.query(InventoryWarehouseZone).filter(
                        InventoryWarehouseZone.owner_id == owner_id,
                        InventoryWarehouseZone.warehouse_id == warehouse.id,
                        InventoryWarehouseZone.code == zone_code,
                    ).first()

                    if existing_zone is not None:
                        bin_item = db.query(InventoryWarehouseBin).filter(
                            InventoryWarehouseBin.owner_id == owner_id,
                            InventoryWarehouseBin.warehouse_id == warehouse.id,
                            InventoryWarehouseBin.zone_id == existing_zone.id,
                            InventoryWarehouseBin.code == bin_code,
                        ).first()

                if bin_item is None:
                    raise HTTPException(
                        status_code=422,
                        detail=f"Opening stock references unknown bin: {warehouse_code}/{zone_code}/{bin_code}.",
                    )

            if not zone_code and not bin_code:
                zone = db.query(InventoryWarehouseZone).filter(
                    InventoryWarehouseZone.owner_id == owner_id,
                    InventoryWarehouseZone.warehouse_id == warehouse.id,
                    InventoryWarehouseZone.code == "UNASSIGNED",
                ).first()
                if zone is None:
                    zone = InventoryWarehouseZone(
                        owner_id=owner_id, warehouse_id=warehouse.id,
                        code="UNASSIGNED", name="Unassigned",
                    )
                    db.add(zone)
                    db.flush()
                    created["zones"] += 1
                bin_item = db.query(InventoryWarehouseBin).filter(
                    InventoryWarehouseBin.owner_id == owner_id,
                    InventoryWarehouseBin.zone_id == zone.id,
                    InventoryWarehouseBin.code == "UNASSIGNED",
                ).first()
                if bin_item is None:
                    bin_item = InventoryWarehouseBin(
                        owner_id=owner_id, warehouse_id=warehouse.id,
                        zone_id=zone.id, code="UNASSIGNED", name="Unassigned",
                    )
                    db.add(bin_item)
                    db.flush()
                    created["bins"] += 1

            quantity = _decimal(_text(node, "quantity"), "quantity")
            if quantity == 0:
                continue

            bin_balance = db.query(InventoryBinStockBalance).filter(
                InventoryBinStockBalance.owner_id == owner_id,
                InventoryBinStockBalance.product_id == product.id,
                InventoryBinStockBalance.bin_id == bin_item.id,
            ).with_for_update().first()
            if bin_balance is not None and Decimal(str(bin_balance.quantity)) > 0:
                skipped.append(f"Opening stock {sku}/{warehouse_code}/{bin_code}: bin already has stock.")
                continue

            if bin_balance is None:
                db.add(InventoryBinStockBalance(
                    owner_id=owner_id, product_id=product.id,
                    bin_id=bin_item.id, quantity=quantity,
                ))
            else:
                bin_balance.quantity = quantity

            stock_balance = db.query(InventoryStockBalance).filter(
                InventoryStockBalance.owner_id == owner_id,
                InventoryStockBalance.product_id == product.id,
                InventoryStockBalance.warehouse_id == warehouse.id,
            ).with_for_update().first()
            if stock_balance is None:
                db.add(InventoryStockBalance(
                    owner_id=owner_id, product_id=product.id,
                    warehouse_id=warehouse.id, quantity=quantity,
                ))
            else:
                stock_balance.quantity = Decimal(str(stock_balance.quantity)) + quantity

            db.add(InventoryStockMovement(
                owner_id=owner_id, product_id=product.id,
                movement_type="receipt", quantity=quantity,
                destination_warehouse_id=warehouse.id,
                destination_bin_id=bin_item.id,
                reference="XML-IMPORT",
                notes="Opening stock imported from MERIDIAN Inventory XML.",
                actor_id=owner_id,
            ))
            created["stock"] += 1
            created["movements"] += 1

        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except (ValueError, IntegrityError) as exc:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail=f"XML import rolled back: {exc}",
        )
    except Exception:
        db.rollback()
        raise

    return {"success": True, "created": created, "skipped": skipped}
