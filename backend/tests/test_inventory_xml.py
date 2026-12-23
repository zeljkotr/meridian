import hashlib
import uuid
import xml.etree.ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.main import app
from app.database import get_db, engine
from app.api.deps import get_current_user
from app.models import Base, User
from app.models.inventory import (
    InventoryProduct, InventoryWarehouse, InventoryStockBalance,
    InventoryStockMovement, InventoryWarehouseZone, InventoryWarehouseBin,
    InventoryBinStockBalance,
)
from app.models.supplier import InventorySupplier, InventoryProductSupplier


def xml_payload(quantity="12"):
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<meridian-inventory version="1.0">
  <metadata>
    <source>XML tests</source>
    <description>Inventory XML test data</description>
  </metadata>
  <suppliers>
    <supplier code="XML-SUP-001">
      <name>XML Test Supplier</name>
      <payment-term-days>30</payment-term-days>
    </supplier>
  </suppliers>
  <products>
    <product sku="XML-PROD-001">
      <name>XML Test Product</name>
      <unit>pcs</unit>
      <unit-cost>25.50</unit-cost>
      <reorder-level>5</reorder-level>
      <active>true</active>
    </product>
  </products>
  <product-suppliers>
    <product-supplier sku="XML-PROD-001" supplier-code="XML-SUP-001">
      <supplier-sku>SUP-PROD-001</supplier-sku>
      <unit-cost>20.00</unit-cost>
      <currency>RSD</currency>
      <moq>2</moq>
      <lead-time-days>5</lead-time-days>
      <preferred>true</preferred>
    </product-supplier>
  </product-suppliers>
  <warehouses>
    <warehouse code="XML-WH-001" name="XML Test Warehouse">
      <location>Test location</location>
      <zones>
        <zone code="XML-ZONE-001" name="Main Zone">
          <bins>
            <bin code="XML-BIN-001" name="Main Bin"/>
          </bins>
        </zone>
      </zones>
    </warehouse>
  </warehouses>
  <opening-stock>
    <stock sku="XML-PROD-001"
           warehouse-code="XML-WH-001"
           zone-code="XML-ZONE-001"
           bin-code="XML-BIN-001">
      <quantity>{quantity}</quantity>
    </stock>
  </opening-stock>
</meridian-inventory>
""".encode("utf-8")


@pytest.fixture
def xml_test_env():
    assert engine.dialect.name == "postgresql"

    connection = engine.connect()
    outer_transaction = connection.begin()

    tables = [
        User.__table__,
        InventoryProduct.__table__,
        InventoryWarehouse.__table__,
        InventoryStockBalance.__table__,
        InventoryStockMovement.__table__,
        InventoryWarehouseZone.__table__,
        InventoryWarehouseBin.__table__,
        InventoryBinStockBalance.__table__,
        InventorySupplier.__table__,
        InventoryProductSupplier.__table__,
    ]
    Base.metadata.create_all(bind=connection, tables=tables, checkfirst=True)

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
            email=f"inventory-xml-{uuid.uuid4().hex}@example.com",
            full_name="Inventory XML Test Admin",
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

        yield TestClient(app, raise_server_exceptions=True), admin

    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(original_overrides)
        db.close()
        if outer_transaction.is_active:
            outer_transaction.rollback()
        connection.close()


def upload_xml(client, path, raw, **params):
    return client.post(
        path,
        params=params,
        files={"file": ("inventory.xml", raw, "application/xml")},
    )


def test_xml_preview_validates_inventory(xml_test_env):
    client, _ = xml_test_env
    raw = xml_payload()

    response = upload_xml(
        client, "/api/inventory/import/xml/preview", raw
    )

    assert response.status_code == 200
    data = response.json()
    assert data["valid"] is True
    assert data["counts"]["suppliers"] == 1
    assert data["counts"]["products"] == 1
    assert data["counts"]["opening-stock"] == 1
    assert data["sha256"] == hashlib.sha256(raw).hexdigest()
    assert data["errors"] == []


def test_xml_preview_rejects_fractional_piece_quantity(xml_test_env):
    client, _ = xml_test_env
    raw = xml_payload(quantity="1.5")

    response = upload_xml(
        client, "/api/inventory/import/xml/preview", raw
    )

    assert response.status_code == 200
    data = response.json()
    assert data["valid"] is False
    assert any("whole-number" in error for error in data["errors"])


def test_xml_preview_rejects_entity_declarations(xml_test_env):
    client, _ = xml_test_env
    raw = b"""<?xml version="1.0"?>
<!DOCTYPE meridian-inventory [<!ENTITY x "unsafe">]>
<meridian-inventory version="1.0"/>
"""

    response = upload_xml(
        client, "/api/inventory/import/xml/preview", raw
    )

    assert response.status_code == 422
    assert "DOCTYPE" in response.json()["detail"]


def test_xml_confirm_imports_catalog_and_opening_stock(xml_test_env):
    client, _ = xml_test_env
    raw = xml_payload()
    digest = hashlib.sha256(raw).hexdigest()

    preview = upload_xml(
        client, "/api/inventory/import/xml/preview", raw
    )
    assert preview.status_code == 200
    assert preview.json()["valid"] is True

    response = upload_xml(
        client,
        "/api/inventory/import/xml/confirm",
        raw,
        expected_sha256=digest,
    )

    assert response.status_code == 200, response.text
    data = response.json()
    assert data["success"] is True
    assert data["created"]["suppliers"] == 1
    assert data["created"]["products"] == 1
    assert data["created"]["relations"] == 1
    assert data["created"]["warehouses"] == 1
    assert data["created"]["zones"] == 1
    assert data["created"]["bins"] == 1
    assert data["created"]["stock"] == 1
    assert data["created"]["movements"] == 1


def test_xml_confirm_rejects_changed_file(xml_test_env):
    client, _ = xml_test_env
    previewed = xml_payload(quantity="12")
    changed = xml_payload(quantity="13")
    digest = hashlib.sha256(previewed).hexdigest()

    response = upload_xml(
        client,
        "/api/inventory/import/xml/confirm",
        changed,
        expected_sha256=digest,
    )

    assert response.status_code == 409
    assert "differs from the preview" in response.json()["detail"]


def test_xml_reimport_does_not_duplicate_opening_stock(xml_test_env):
    client, _ = xml_test_env
    raw = xml_payload()
    digest = hashlib.sha256(raw).hexdigest()

    first = upload_xml(
        client, "/api/inventory/import/xml/confirm",
        raw, expected_sha256=digest,
    )
    assert first.status_code == 200, first.text

    second = upload_xml(
        client, "/api/inventory/import/xml/confirm",
        raw, expected_sha256=digest,
    )
    assert second.status_code == 200, second.text
    assert second.json()["created"]["stock"] == 0
    assert second.json()["created"]["movements"] == 0


def test_xml_export_returns_parseable_inventory(xml_test_env):
    client, _ = xml_test_env
    raw = xml_payload()
    digest = hashlib.sha256(raw).hexdigest()

    imported = upload_xml(
        client,
        "/api/inventory/import/xml/confirm",
        raw,
        expected_sha256=digest,
    )
    assert imported.status_code == 200, imported.text

    response = client.get("/api/inventory/export/xml")

    assert response.status_code == 200
    assert "application/xml" in response.headers["content-type"]
    root = ET.fromstring(response.content)
    assert root.tag == "meridian-inventory"
    assert root.get("version") == "1.0"
    assert root.find("./products/product[@sku='XML-PROD-001']") is not None
    assert root.find("./suppliers/supplier[@code='XML-SUP-001']") is not None
    assert root.find("./opening-stock/stock[@sku='XML-PROD-001']") is not None


@pytest.mark.parametrize(
    ("attribute", "value", "expected_error"),
    [
        ("zone-code", "XML-ZONE-MISSING", "unknown zone"),
        ("bin-code", "XML-BIN-MISSING", "does not exist in zone"),
        ("bin-code", None, "must be provided together"),
    ],
)
def test_xml_preview_rejects_invalid_stock_location(
    xml_test_env, attribute, value, expected_error
):
    client, _ = xml_test_env
    root = ET.fromstring(xml_payload())
    stock = root.find("./opening-stock/stock")

    if value is None:
        stock.attrib.pop(attribute, None)
    else:
        stock.set(attribute, value)

    raw = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    response = upload_xml(
        client, "/api/inventory/import/xml/preview", raw
    )

    assert response.status_code == 200
    data = response.json()
    assert data["valid"] is False
    assert any(expected_error in error for error in data["errors"])
