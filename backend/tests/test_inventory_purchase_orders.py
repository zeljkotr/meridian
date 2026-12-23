import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.main import app
from app.database import get_db, engine
from app.api.deps import get_current_user
from app.models import Base, User
from app.models.inventory import InventoryProduct, InventoryWarehouse
from app.models.supplier import InventorySupplier, InventoryProductSupplier
from app.models.purchase_order import (
    InventoryPurchaseOrder,
    InventoryPurchaseOrderLine,
)


@pytest.fixture
def purchasing_env():
    assert engine.dialect.name == "postgresql"

    connection = engine.connect()
    transaction = connection.begin()

    tables = [
        User.__table__,
        InventoryProduct.__table__,
        InventoryWarehouse.__table__,
        InventorySupplier.__table__,
        InventoryProductSupplier.__table__,
        InventoryPurchaseOrder.__table__,
        InventoryPurchaseOrderLine.__table__,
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
        suffix = uuid.uuid4().hex

        admin = User(
            email=f"po-admin-{suffix}@example.com",
            full_name="Purchasing Test Admin",
            hashed_password="test",
            is_active=True,
            is_superuser=True,
            role="admin",
        )
        other = User(
            email=f"po-other-{suffix}@example.com",
            full_name="Purchasing Test Other",
            hashed_password="test",
            is_active=True,
            is_superuser=False,
            role="user",
        )
        db.add_all([admin, other])
        db.flush()

        warehouse = InventoryWarehouse(
            owner_id=admin.id,
            code=f"PO-WH-{suffix[:10]}",
            name="Purchasing Warehouse",
            is_active=True,
        )
        foreign_warehouse = InventoryWarehouse(
            owner_id=other.id,
            code=f"PO-FW-{suffix[:10]}",
            name="Foreign Warehouse",
            is_active=True,
        )
        supplier = InventorySupplier(
            owner_id=admin.id,
            name=f"Purchasing Supplier {suffix[:8]}",
            is_active=True,
        )
        foreign_supplier = InventorySupplier(
            owner_id=other.id,
            name=f"Foreign Supplier {suffix[:8]}",
            is_active=True,
        )
        db.add_all([
            warehouse, foreign_warehouse, supplier, foreign_supplier
        ])
        db.flush()

        product = InventoryProduct(
            owner_id=admin.id,
            sku=f"PO-{suffix[:12]}",
            name="Purchasing Test Product",
            unit="pcs",
            unit_cost=Decimal("12.5000"),
            reorder_level=0,
            is_active=True,
        )
        foreign_product = InventoryProduct(
            owner_id=other.id,
            sku=f"FPO-{suffix[:11]}",
            name="Foreign Product",
            unit="pcs",
            unit_cost=10,
            reorder_level=0,
            is_active=True,
        )
        db.add_all([product, foreign_product])
        db.flush()

        relation = InventoryProductSupplier(
            owner_id=admin.id,
            product_id=product.id,
            supplier_id=supplier.id,
            purchase_price=Decimal("11.2500"),
            currency="RSD",
            is_preferred=True,
        )
        db.add(relation)
        db.commit()

        active_user = {"user": admin}

        def override_db():
            session = TestingSession()
            try:
                yield session
            finally:
                session.close()

        app.dependency_overrides[get_db] = override_db
        app.dependency_overrides[get_current_user] = (
            lambda: active_user["user"]
        )

        client = TestClient(app, raise_server_exceptions=True)

        yield {
            "client": client,
            "admin": admin,
            "other": other,
            "warehouse": warehouse,
            "foreign_warehouse": foreign_warehouse,
            "supplier": supplier,
            "foreign_supplier": foreign_supplier,
            "product": product,
            "foreign_product": foreign_product,
            "active_user": active_user,
            "session_factory": TestingSession,
        }

    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(original_overrides)
        db.close()
        if transaction.is_active:
            transaction.rollback()
        connection.close()


def order_payload(env, **overrides):
    data = {
        "supplier_id": env["supplier"].id,
        "warehouse_id": env["warehouse"].id,
        "order_date": date.today().isoformat(),
        "expected_date": (date.today() + timedelta(days=10)).isoformat(),
        "currency": "RSD",
        "lines": [
            {
                "product_id": env["product"].id,
                "quantity": 4,
            }
        ],
    }
    data.update(overrides)
    return data


def create_order(env, **overrides):
    response = env["client"].post(
        "/api/inventory/purchase-orders",
        json=order_payload(env, **overrides),
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_create_purchase_order_with_supplier_price(purchasing_env):
    env = purchasing_env
    result = create_order(env)

    assert result["status"] == "draft"
    assert result["currency"] == "RSD"
    assert result["supplier_id"] == env["supplier"].id
    assert result["warehouse_id"] == env["warehouse"].id
    assert result["subtotal"] == 45.0
    assert result["total_amount"] == 45.0
    assert len(result["lines"]) == 1
    assert result["lines"][0]["quantity"] == 4.0
    assert result["lines"][0]["unit_price"] == 11.25
    assert result["lines"][0]["line_total"] == 45.0
    assert result["lines"][0]["received_quantity"] == 0


def test_automatic_order_number_and_custom_number(purchasing_env):
    env = purchasing_env

    automatic = create_order(env)
    assert automatic["order_number"].startswith("PO-")

    custom = create_order(
        env,
        order_number=f"CUSTOM-{uuid.uuid4().hex[:8]}",
    )
    assert custom["order_number"].startswith("CUSTOM-")


def test_get_and_filter_purchase_orders(purchasing_env):
    env = purchasing_env
    first = create_order(env)
    second = create_order(env)

    response = env["client"].get(
        f"/api/inventory/purchase-orders/{first['id']}"
    )
    assert response.status_code == 200
    assert response.json()["id"] == first["id"]

    response = env["client"].get(
        "/api/inventory/purchase-orders",
        params={"status": "draft"},
    )
    assert response.status_code == 200
    ids = {item["id"] for item in response.json()}
    assert first["id"] in ids
    assert second["id"] in ids

    response = env["client"].get(
        "/api/inventory/purchase-orders",
        params={"supplier_id": env["supplier"].id},
    )
    assert response.status_code == 200
    assert all(
        item["supplier_id"] == env["supplier"].id
        for item in response.json()
    )


def test_purchase_order_status_transitions(purchasing_env):
    env = purchasing_env
    order = create_order(env)
    url = f"/api/inventory/purchase-orders/{order['id']}/status"

    submitted = env["client"].patch(
        url, json={"status": "submitted"}
    )
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["status"] == "submitted"

    cancelled = env["client"].patch(
        url, json={"status": "cancelled"}
    )
    assert cancelled.status_code == 409, cancelled.text


def test_invalid_status_is_rejected(purchasing_env):
    env = purchasing_env
    order = create_order(env)

    response = env["client"].patch(
        f"/api/inventory/purchase-orders/{order['id']}/status",
        json={"status": "received"},
    )
    assert response.status_code == 422, response.text


def test_fractional_quantity_rejected_for_pcs(purchasing_env):
    env = purchasing_env

    response = env["client"].post(
        "/api/inventory/purchase-orders",
        json=order_payload(
            env,
            lines=[{
                "product_id": env["product"].id,
                "quantity": 2.5,
            }],
        ),
    )
    assert response.status_code == 422, response.text
    assert "whole-number" in response.text


def test_foreign_supplier_warehouse_and_product_rejected(purchasing_env):
    env = purchasing_env
    client = env["client"]

    response = client.post(
        "/api/inventory/purchase-orders",
        json=order_payload(env, supplier_id=env["foreign_supplier"].id),
    )
    assert response.status_code == 404

    response = client.post(
        "/api/inventory/purchase-orders",
        json=order_payload(env, warehouse_id=env["foreign_warehouse"].id),
    )
    assert response.status_code == 404

    response = client.post(
        "/api/inventory/purchase-orders",
        json=order_payload(
            env,
            lines=[{
                "product_id": env["foreign_product"].id,
                "quantity": 2,
            }],
        ),
    )
    assert response.status_code == 404


def test_invalid_expected_date_rejected(purchasing_env):
    env = purchasing_env

    response = env["client"].post(
        "/api/inventory/purchase-orders",
        json=order_payload(
            env,
            order_date=date.today().isoformat(),
            expected_date=(date.today() - timedelta(days=1)).isoformat(),
        ),
    )
    assert response.status_code == 422


def test_purchase_orders_are_owner_scoped(purchasing_env):
    env = purchasing_env
    order = create_order(env)

    env["active_user"]["user"] = env["other"]

    response = env["client"].get(
        f"/api/inventory/purchase-orders/{order['id']}"
    )
    assert response.status_code == 404

    response = env["client"].get("/api/inventory/purchase-orders")
    assert response.status_code == 200
    assert all(item["id"] != order["id"] for item in response.json())


def test_duplicate_order_number_rejected_by_database(purchasing_env):
    env = purchasing_env
    number = f"DUP-{uuid.uuid4().hex[:10]}"

    create_order(env, order_number=number)

    response = env["client"].post(
        "/api/inventory/purchase-orders",
        json=order_payload(env, order_number=number),
    )
    assert response.status_code == 500 or response.status_code == 409
