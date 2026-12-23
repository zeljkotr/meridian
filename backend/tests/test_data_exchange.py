import uuid
import xml.etree.ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.main import app
from app.database import get_db, engine
from app.api.deps import get_current_user
from app.api.data_exchange import _record_key
from app.models import Base, User
from app.models.inventory import InventoryProduct
from app.models.supplier import InventorySupplier, InventoryProductSupplier


def universal_xml(records, category="inventory_catalog"):
    root = ET.Element(
        "meridian-data-exchange",
        {"format": "MERIDIAN-UNIVERSAL-XML", "version": "1.0"},
    )
    categories = ET.SubElement(root, "categories")
    category_node = ET.SubElement(categories, "category", {"name": category})
    for record in records:
        category_node.append(record)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def supplier_record(key="supplier-key-001"):
    record = ET.Element(
        "record",
        {"entity": "inventory_suppliers", "key": key},
    )
    ET.SubElement(record, "field", {"name": "code"}).text = "TEST-SUP-001"
    ET.SubElement(record, "field", {"name": "name"}).text = "Test Supplier"
    return record


@pytest.fixture
def exchange_test_env():
    assert engine.dialect.name == "postgresql"

    connection = engine.connect()
    outer_transaction = connection.begin()

    tables = [
        User.__table__,
        InventorySupplier.__table__,
        InventoryProduct.__table__,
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
            email=f"data-exchange-{uuid.uuid4().hex}@example.com",
            full_name="Data Exchange Test Admin",
            hashed_password="not-a-real-password",
            is_active=True,
            is_superuser=True,
            role="admin",
        )
        db.add(admin)
        db.commit()

        def override_db():
            session = TestingSession()
            try:
                yield session
            finally:
                session.close()

        app.dependency_overrides[get_db] = override_db
        app.dependency_overrides[get_current_user] = lambda: admin

        yield TestClient(app, raise_server_exceptions=True), db

    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(original_overrides)
        db.close()
        if outer_transaction.is_active:
            outer_transaction.rollback()
        connection.close()


def preview(client, payload):
    return client.post(
        "/api/data-exchange/import/xml/preview",
        content=payload,
        headers={"Content-Type": "application/xml"},
    )


def test_preview_accepts_valid_xml_without_importing(exchange_test_env):
    client, db = exchange_test_env

    before = db.query(InventorySupplier).count()
    response = preview(client, universal_xml([supplier_record()]))

    assert response.status_code == 200
    data = response.json()
    assert data["valid"] is True
    assert data["total_records"] == 1
    assert data["categories"]["inventory_catalog"] == 1
    assert data["sha256"]
    assert db.query(InventorySupplier).count() == before


def test_preview_rejects_malformed_xml(exchange_test_env):
    client, _ = exchange_test_env
    response = preview(client, b"<meridian-data-exchange>")
    assert response.status_code == 422


def test_preview_rejects_doctype_and_entity(exchange_test_env):
    client, _ = exchange_test_env
    payload = b"""<!DOCTYPE x [<!ENTITY test "bad">]>
    <meridian-data-exchange/>"""
    response = preview(client, payload)
    assert response.status_code == 400


def test_preview_rejects_unknown_category(exchange_test_env):
    client, _ = exchange_test_env
    response = preview(
        client,
        universal_xml([], category="emails"),
    )
    assert response.status_code == 422


def test_preview_reports_duplicate_record_keys(exchange_test_env):
    client, _ = exchange_test_env
    response = preview(
        client,
        universal_xml([
            supplier_record("duplicate-key"),
            supplier_record("duplicate-key"),
        ]),
    )

    assert response.status_code == 200
    data = response.json()
    assert data["valid"] is False
    assert len(data["duplicates_in_file"]) == 1


def test_preview_rejects_unapproved_model_field(exchange_test_env):
    client, _ = exchange_test_env
    record = supplier_record()
    ET.SubElement(record, "field", {"name": "owner_id"}).text = "1"

    response = preview(client, universal_xml([record]))
    assert response.status_code == 422


def test_preview_rejects_invalid_integer(exchange_test_env):
    client, _ = exchange_test_env
    record = supplier_record()
    ET.SubElement(record, "field", {"name": "payment_terms_days"}).text = "thirty"

    response = preview(client, universal_xml([record]))
    assert response.status_code == 422
    assert "integer" in response.json()["detail"].lower()


def test_preview_rejects_invalid_boolean(exchange_test_env):
    client, _ = exchange_test_env
    record = supplier_record()
    ET.SubElement(record, "field", {"name": "is_active"}).text = "yes"

    response = preview(client, universal_xml([record]))
    assert response.status_code == 422
    assert "boolean" in response.json()["detail"].lower()



def product_record(key):
    record = ET.Element(
        "record",
        {"entity": "inventory_products", "key": key},
    )
    ET.SubElement(record, "field", {"name": "sku"}).text = "TEST-PROD-001"
    ET.SubElement(record, "field", {"name": "name"}).text = "Test Product"
    return record


def relation_record(product_key, supplier_key="supplier-key-001"):
    record = ET.Element(
        "record",
        {"entity": "inventory_product_suppliers", "key": "relation-key-001"},
    )
    ET.SubElement(
        record, "reference",
        {"field": "product_id", "entity": "inventory_products", "key": product_key},
    )
    ET.SubElement(
        record, "reference",
        {"field": "supplier_id", "entity": "inventory_suppliers", "key": supplier_key},
    )
    return record


def test_preview_accepts_reference_to_existing_same_owner_product(exchange_test_env):
    client, db = exchange_test_env
    admin = db.query(User).filter(User.email.like("data-exchange-%")).first()

    product = InventoryProduct(
        owner_id=admin.id,
        sku="EXISTING-PROD-001",
        name="Existing Product",
    )
    supplier = InventorySupplier(
        owner_id=admin.id,
        code="EXISTING-SUP-001",
        name="Existing Supplier",
    )
    db.add_all([product, supplier])
    db.flush()

    product_key = _record_key(product, db, admin)
    supplier_key = _record_key(supplier, db, admin)
    db.commit()

    response = preview(
        client,
        universal_xml([relation_record(product_key, supplier_key)]),
    )

    assert response.status_code == 200
    assert response.json()["valid"] is True


def test_preview_rejects_reference_to_another_owners_product(exchange_test_env):
    client, db = exchange_test_env
    admin = db.query(User).filter(User.email.like("data-exchange-%")).first()

    other_user = User(
        email=f"data-exchange-other-{uuid.uuid4().hex}@example.com",
        full_name="Other Test User",
        hashed_password="not-a-real-password",
        is_active=True,
        is_superuser=False,
        role="user",
    )
    db.add(other_user)
    db.flush()

    product = InventoryProduct(
        owner_id=other_user.id,
        sku="OTHER-PROD-001",
        name="Other Owner Product",
    )
    supplier = InventorySupplier(
        owner_id=admin.id,
        code="OWN-SUP-001",
        name="Own Supplier",
    )
    db.add_all([product, supplier])
    db.flush()

    product_key = _record_key(product, db, other_user)
    supplier_key = _record_key(supplier, db, admin)
    db.commit()

    response = preview(
        client,
        universal_xml([relation_record(product_key, supplier_key)]),
    )

    assert response.status_code == 422
    assert "unresolved" in response.json()["detail"].lower()


def test_preview_rejects_unresolved_reference(exchange_test_env):
    client, _ = exchange_test_env

    supplier = supplier_record("supplier-key-001")
    relation = ET.Element(
        "record",
        {"entity": "inventory_product_suppliers", "key": "relation-key-001"},
    )
    ET.SubElement(
        relation,
        "reference",
        {
            "field": "product_id",
            "entity": "inventory_products",
            "key": "missing-product-key",
        },
    )
    ET.SubElement(
        relation,
        "reference",
        {
            "field": "supplier_id",
            "entity": "inventory_suppliers",
            "key": "supplier-key-001",
        },
    )

    response = preview(client, universal_xml([supplier, relation]))
    assert response.status_code == 422
    assert "unresolved" in response.json()["detail"].lower()
