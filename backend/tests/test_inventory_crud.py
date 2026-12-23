import pytest
import uuid
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.main import app
from app.database import get_db, engine
from app.api.deps import get_current_user
from app.models import Base, User
from app.models.inventory import (
    InventoryProduct,
    InventoryWarehouse,
    InventoryStockBalance,
    InventoryStockMovement,
    InventoryWarehouseZone,
    InventoryWarehouseBin,
    InventoryBinStockBalance,
)


@pytest.fixture
def inventory_test_env():
    assert engine.dialect.name == "postgresql", (
        f"PostgreSQL is mandatory; detected: {engine.dialect.name}"
    )

    connection = engine.connect()
    outer_transaction = connection.begin()

    Base.metadata.create_all(
        bind=connection,
        tables=[
            User.__table__,
            InventoryProduct.__table__,
            InventoryWarehouse.__table__,
            InventoryStockBalance.__table__,
            InventoryStockMovement.__table__,
            InventoryWarehouseZone.__table__,
            InventoryWarehouseBin.__table__,
            InventoryBinStockBalance.__table__,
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
            email="inventory-crud-admin@example.com",
            full_name="Inventory CRUD Admin",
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

        client = TestClient(app, raise_server_exceptions=True)
        yield client, admin

    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(original_overrides)
        db.close()

        if outer_transaction.is_active:
            outer_transaction.rollback()

        connection.close()


def product_payload(index: int):
    return {
        "sku": f"INV-CRUD-{index:03d}",
        "name": f"Inventory Test Product {index:03d}",
        "category": "CRUD Test",
        "description": f"Temporary inventory CRUD product {index:03d}",
        "unit": "pcs",
        "unit_cost": "10.50",
        "reorder_level": "5",
    }


def warehouse_payload(index: int):
    return {
        "code": f"WH-CRUD-{index:03d}",
        "name": f"CRUD Test Warehouse {index:03d}",
        "location": f"Test Location {index:03d}",
    }


def test_inventory_supplier_product_supplier_e2e(inventory_test_env):
    client, _ = inventory_test_env

    product = client.post(
        "/api/inventory/products",
        json=product_payload(901),
    )
    assert product.status_code == 201
    product_id = product.json()["id"]

    supplier = client.post(
        "/api/inventory/suppliers",
        json={
            "name": "Inventory E2E Supplier 901",
            "contact_person": "Supplier Test Contact",
            "email": "supplier-901@example.com",
            "phone": "+38160000901",
            "website": "https://supplier-901.example.com",
            "tax_id": "E2E-901",
            "address": "Test Supplier Address",
            "city": "Belgrade",
            "country": "Serbia",
            "payment_terms_days": 30,
            "notes": "Supplier E2E test",
        },
    )
    assert supplier.status_code == 201
    supplier_id = supplier.json()["id"]

    relation = client.post(
        f"/api/inventory/products/{product_id}/suppliers",
        json={
            "supplier_id": supplier_id,
            "supplier_sku": "SUP-901-SKU",
            "purchase_price": "125.50",
            "currency": "RSD",
            "minimum_order_quantity": "10",
            "lead_time_days": 7,
            "is_preferred": True,
            "notes": "Preferred supplier E2E test",
        },
    )
    assert relation.status_code == 201
    relation_data = relation.json()
    relation_id = relation_data["id"]

    assert relation_data["product_id"] == product_id
    assert relation_data["supplier_id"] == supplier_id
    assert relation_data["supplier_sku"] == "SUP-901-SKU"
    assert float(relation_data["purchase_price"]) == 125.50
    assert relation_data["currency"] == "RSD"
    assert float(relation_data["minimum_order_quantity"]) == 10.0
    assert relation_data["lead_time_days"] == 7
    assert relation_data["is_preferred"] is True

    listed = client.get(
        f"/api/inventory/products/{product_id}/suppliers"
    )
    assert listed.status_code == 200
    listed_data = listed.json()

    matching = [
        item for item in listed_data
        if item["id"] == relation_id
    ]
    assert len(matching) == 1
    assert matching[0]["supplier_id"] == supplier_id
    assert matching[0]["is_preferred"] is True

    second_supplier = client.post(
        "/api/inventory/suppliers",
        json={
            "name": "Inventory E2E Supplier 902",
            "payment_terms_days": 45,
        },
    )
    assert second_supplier.status_code == 201
    second_supplier_id = second_supplier.json()["id"]

    second_relation = client.post(
        f"/api/inventory/products/{product_id}/suppliers",
        json={
            "supplier_id": second_supplier_id,
            "supplier_sku": "SUP-902-SKU",
            "purchase_price": "120.00",
            "currency": "RSD",
            "minimum_order_quantity": "5",
            "lead_time_days": 5,
            "is_preferred": False,
        },
    )
    assert second_relation.status_code == 201
    second_relation_id = second_relation.json()["id"]

    preferred = client.put(
        f"/api/inventory/products/{product_id}/suppliers/{second_relation_id}",
        json={
            "supplier_id": second_supplier_id,
            "supplier_sku": "SUP-902-SKU",
            "purchase_price": "120.00",
            "currency": "RSD",
            "minimum_order_quantity": "5",
            "lead_time_days": 5,
            "is_preferred": True,
        },
    )
    assert preferred.status_code == 200
    assert preferred.json()["is_preferred"] is True

    refreshed = client.get(
        f"/api/inventory/products/{product_id}/suppliers"
    )
    assert refreshed.status_code == 200
    refreshed_by_id = {
        item["id"]: item for item in refreshed.json()
    }
    assert refreshed_by_id[second_relation_id]["is_preferred"] is True
    assert refreshed_by_id[relation_id]["is_preferred"] is False

    removed = client.delete(
        f"/api/inventory/products/{product_id}/suppliers/{relation_id}"
    )
    assert removed.status_code == 200

    after_remove = client.get(
        f"/api/inventory/products/{product_id}/suppliers"
    )
    assert after_remove.status_code == 200
    assert all(
        item["id"] != relation_id
        for item in after_remove.json()
    )

    deactivated = client.delete(
        f"/api/inventory/suppliers/{supplier_id}"
    )
    assert deactivated.status_code == 200
    assert deactivated.json()["is_active"] is False

    supplier_after = client.get(
        f"/api/inventory/suppliers/{supplier_id}"
    )
    assert supplier_after.status_code == 200
    assert supplier_after.json()["is_active"] is False


def test_inventory_product_crud_50_items(inventory_test_env):
    client, _ = inventory_test_env

    created_ids = []

    for index in range(1, 51):
        response = client.post(
            "/api/inventory/products",
            json=product_payload(index),
        )

        assert response.status_code == 201, (
            f"Product {index} creation failed: "
            f"{response.status_code} {response.text}"
        )

        data = response.json()
        assert data["sku"] == f"INV-CRUD-{index:03d}"
        assert data["name"] == f"Inventory Test Product {index:03d}"
        assert data["is_active"] is True

        created_ids.append(data["id"])

    response = client.get("/api/inventory/products")
    assert response.status_code == 200

    products = response.json()
    created_skus = {
        item["sku"]
        for item in products
        if item["id"] in created_ids
    }

    assert len(created_skus) == 50
    assert created_skus == {
        f"INV-CRUD-{index:03d}" for index in range(1, 51)
    }

    search_response = client.get(
        "/api/inventory/products",
        params={"search": "INV-CRUD-025"},
    )
    assert search_response.status_code == 200

    search_results = search_response.json()
    assert len(search_results) == 1
    assert search_results[0]["sku"] == "INV-CRUD-025"

    product_id = created_ids[24]

    update_response = client.put(
        f"/api/inventory/products/{product_id}",
        json={
            "sku": "INV-CRUD-025-UPDATED",
            "name": "Updated Inventory Test Product",
            "category": "Updated Category",
            "description": "Updated CRUD product",
            "unit": "kg",
            "unit_cost": "25.75",
            "reorder_level": "8",
        },
    )

    assert update_response.status_code == 200
    updated = update_response.json()
    assert updated["id"] == product_id
    assert updated["sku"] == "INV-CRUD-025-UPDATED"
    assert updated["name"] == "Updated Inventory Test Product"
    assert updated["unit"] == "kg"

    delete_response = client.delete(
        f"/api/inventory/products/{created_ids[49]}"
    )
    assert delete_response.status_code == 200
    delete_data = delete_response.json()
    assert delete_data["success"] is True
    assert delete_data["id"] == created_ids[49]

    final_response = client.get("/api/inventory/products")
    assert final_response.status_code == 200

    final_ids = {item["id"] for item in final_response.json()}

    assert created_ids[49] not in final_ids
    assert product_id in final_ids


def test_inventory_warehouse_crud(inventory_test_env):
    client, _ = inventory_test_env

    created_ids = []

    for index in range(1, 4):
        response = client.post(
            "/api/inventory/warehouses",
            json=warehouse_payload(index),
        )

        assert response.status_code == 201, (
            f"Warehouse {index} creation failed: "
            f"{response.status_code} {response.text}"
        )

        data = response.json()
        assert data["code"] == f"WH-CRUD-{index:03d}"
        assert data["is_active"] is True

        created_ids.append(data["id"])

    list_response = client.get("/api/inventory/warehouses")
    assert list_response.status_code == 200

    listed_ids = {
        item["id"]
        for item in list_response.json()
        if item["id"] in created_ids
    }
    assert len(listed_ids) == 3

    update_response = client.put(
        f"/api/inventory/warehouses/{created_ids[0]}",
        json={
            "code": "WH-CRUD-001-UPDATED",
            "name": "Updated CRUD Warehouse",
            "location": "Updated Location",
        },
    )

    assert update_response.status_code == 200
    updated = update_response.json()
    assert updated["code"] == "WH-CRUD-001-UPDATED"
    assert updated["name"] == "Updated CRUD Warehouse"

    delete_response = client.delete(
        f"/api/inventory/warehouses/{created_ids[2]}"
    )

    assert delete_response.status_code == 200
    delete_data = delete_response.json()
    assert delete_data["success"] is True
    assert delete_data["id"] == created_ids[2]

    final_response = client.get("/api/inventory/warehouses")
    assert final_response.status_code == 200

    final_ids = {item["id"] for item in final_response.json()}
    assert created_ids[2] not in final_ids
    assert created_ids[0] in final_ids
    assert created_ids[1] in final_ids


def test_inventory_stock_movements_and_balances(inventory_test_env):
    client, _ = inventory_test_env

    product_response = client.post(
        "/api/inventory/products",
        json={
            "sku": "INV-MOVE-001",
            "name": "Movement Test Product",
            "category": "Movement Test",
            "description": "Temporary movement test product",
            "unit": "pcs",
            "unit_cost": "20.00",
            "reorder_level": "10",
        },
    )
    assert product_response.status_code == 201
    product = product_response.json()
    product_id = product["id"]

    warehouse_1_response = client.post(
        "/api/inventory/warehouses",
        json={
            "code": "WH-MOVE-001",
            "name": "Movement Warehouse 1",
            "location": "Test Location 1",
        },
    )
    assert warehouse_1_response.status_code == 201
    warehouse_1 = warehouse_1_response.json()

    warehouse_2_response = client.post(
        "/api/inventory/warehouses",
        json={
            "code": "WH-MOVE-002",
            "name": "Movement Warehouse 2",
            "location": "Test Location 2",
        },
    )
    assert warehouse_2_response.status_code == 201
    warehouse_2 = warehouse_2_response.json()

    wh1 = warehouse_1["id"]
    wh2 = warehouse_2["id"]

    receipt = client.post(
        "/api/inventory/movements",
        json={
            "product_id": product_id,
            "movement_type": "receipt",
            "quantity": "100",
            "destination_warehouse_id": wh1,
            "reference": "TEST-RECEIPT-001",
            "notes": "Initial test receipt",
        },
    )

    assert receipt.status_code == 201
    receipt_data = receipt.json()
    assert receipt_data["movement_type"] == "receipt"
    assert receipt_data["quantity"] == 100.0
    assert receipt_data["destination_warehouse_id"] == wh1
    assert receipt_data["source_warehouse_id"] is None

    issue = client.post(
        "/api/inventory/movements",
        json={
            "product_id": product_id,
            "movement_type": "issue",
            "quantity": "20",
            "source_warehouse_id": wh1,
            "reference": "TEST-ISSUE-001",
            "notes": "Test issue",
        },
    )

    assert issue.status_code == 201
    issue_data = issue.json()
    assert issue_data["movement_type"] == "issue"
    assert issue_data["quantity"] == 20.0
    assert issue_data["source_warehouse_id"] == wh1
    assert issue_data["destination_warehouse_id"] is None

    transfer = client.post(
        "/api/inventory/movements",
        json={
            "product_id": product_id,
            "movement_type": "transfer",
            "quantity": "30",
            "source_warehouse_id": wh1,
            "destination_warehouse_id": wh2,
            "reference": "TEST-TRANSFER-001",
            "notes": "Test warehouse transfer",
        },
    )

    assert transfer.status_code == 201
    transfer_data = transfer.json()
    assert transfer_data["movement_type"] == "transfer"
    assert transfer_data["quantity"] == 30.0
    assert transfer_data["source_warehouse_id"] == wh1
    assert transfer_data["destination_warehouse_id"] == wh2

    stock_response = client.get("/api/inventory/stock")
    assert stock_response.status_code == 200

    stock = [
        item
        for item in stock_response.json()
        if item["product_id"] == product_id
    ]

    assert len(stock) == 2

    stock_by_warehouse = {
        item["warehouse_id"]: item["quantity"]
        for item in stock
    }

    assert stock_by_warehouse[wh1] == 50.0
    assert stock_by_warehouse[wh2] == 30.0

    insufficient_issue = client.post(
        "/api/inventory/movements",
        json={
            "product_id": product_id,
            "movement_type": "issue",
            "quantity": "60",
            "source_warehouse_id": wh1,
            "reference": "TEST-ISSUE-INSUFFICIENT",
        },
    )

    assert insufficient_issue.status_code == 409
    error_detail = insufficient_issue.json()["detail"]
    assert error_detail["message"] == "Insufficient available stock."
    assert error_detail["on_hand"] == 50.0
    assert error_detail["reserved"] == 0.0
    assert error_detail["available"] == 50.0

    same_warehouse_transfer = client.post(
        "/api/inventory/movements",
        json={
            "product_id": product_id,
            "movement_type": "transfer",
            "quantity": "5",
            "source_warehouse_id": wh1,
            "destination_warehouse_id": wh1,
        },
    )

    assert same_warehouse_transfer.status_code == 422
    assert same_warehouse_transfer.json()["detail"] == (
        "Source and destination warehouses must differ."
    )

    invalid_receipt = client.post(
        "/api/inventory/movements",
        json={
            "product_id": product_id,
            "movement_type": "receipt",
            "quantity": "5",
            "source_warehouse_id": wh1,
            "destination_warehouse_id": wh2,
        },
    )

    assert invalid_receipt.status_code == 422
    assert invalid_receipt.json()["detail"] == (
        "Receipt requires only a destination warehouse."
    )

    movements_response = client.get(
        "/api/inventory/movements",
        params={"limit": 100},
    )
    assert movements_response.status_code == 200

    movements = [
        item
        for item in movements_response.json()
        if item["product_id"] == product_id
    ]

    assert len(movements) == 3
    assert {item["movement_type"] for item in movements} == {
        "receipt",
        "issue",
        "transfer",
    }

    dashboard_response = client.get("/api/inventory/dashboard")
    assert dashboard_response.status_code == 200

    dashboard = dashboard_response.json()
    assert dashboard["total_units"] == 80.0
    assert dashboard["stock_value"] == 1600.0


def test_inventory_user_data_isolation(inventory_test_env):
    client, admin = inventory_test_env

    from app.database import SessionLocal

    db = SessionLocal()
    try:
        member = User(
            email=f"inventory-isolation-{uuid.uuid4().hex}@example.com",
            full_name="Inventory Isolation Member",
            hashed_password="not-a-real-password",
            is_active=True,
            is_superuser=False,
            role="user",
        )
        db.add(member)
        db.commit()
        db.refresh(member)

        owner_product = client.post(
            "/api/inventory/products",
            json={
                "sku": "INV-OWNER-001",
                "name": "Owner Product",
                "category": "Isolation Test",
                "unit": "pcs",
                "unit_cost": "25.00",
                "reorder_level": "5",
            },
        )
        assert owner_product.status_code == 201
        owner_product_id = owner_product.json()["id"]

        owner_warehouse = client.post(
            "/api/inventory/warehouses",
            json={
                "code": "WH-OWNER-001",
                "name": "Owner Warehouse",
                "location": "Owner Location",
            },
        )
        assert owner_warehouse.status_code == 201
        owner_warehouse_id = owner_warehouse.json()["id"]

        receipt = client.post(
            "/api/inventory/movements",
            json={
                "product_id": owner_product_id,
                "movement_type": "receipt",
                "quantity": "40",
                "destination_warehouse_id": owner_warehouse_id,
                "reference": "ISOLATION-RECEIPT",
            },
        )
        assert receipt.status_code == 201

        app.dependency_overrides[get_current_user] = lambda: member

        products = client.get("/api/inventory/products")
        assert products.status_code == 200
        assert all(item["id"] != owner_product_id for item in products.json())

        warehouses = client.get("/api/inventory/warehouses")
        assert warehouses.status_code == 200
        assert all(item["id"] != owner_warehouse_id for item in warehouses.json())

        stock = client.get("/api/inventory/stock")
        assert stock.status_code == 200
        assert all(item["product_id"] != owner_product_id for item in stock.json())

        movements = client.get(
            "/api/inventory/movements",
            params={"limit": 100},
        )
        assert movements.status_code == 200
        assert all(item["product_id"] != owner_product_id for item in movements.json())

        dashboard = client.get("/api/inventory/dashboard")
        assert dashboard.status_code == 200
        assert dashboard.json()["total_products"] == 0
        assert dashboard.json()["total_units"] == 0.0
        assert dashboard.json()["stock_value"] == 0.0

        forbidden_update = client.put(
            f"/api/inventory/products/{owner_product_id}",
            json={
                "sku": "INV-HACK-001",
                "name": "Unauthorized Product",
                "category": "Isolation Test",
                "unit": "pcs",
                "unit_cost": "99.00",
                "reorder_level": "0",
            },
        )
        assert forbidden_update.status_code == 404

        forbidden_delete = client.delete(
            f"/api/inventory/products/{owner_product_id}"
        )
        assert forbidden_delete.status_code == 404

    finally:
        app.dependency_overrides[get_current_user] = lambda: admin
        db.close()


def test_inventory_product_warehouse_persistence(inventory_test_env):
    client, admin = inventory_test_env

    warehouse_ids = []

    for index in range(1, 4):
        response = client.post(
            "/api/inventory/warehouses",
            json=warehouse_payload(100 + index),
        )
        assert response.status_code == 201, (
            f"Warehouse {index} creation failed: "
            f"{response.status_code} {response.text}"
        )
        warehouse_ids.append(response.json()["id"])

    wh1, wh2, wh3 = warehouse_ids

    product_response = client.post(
        "/api/inventory/products",
        json=product_payload(100),
    )
    assert product_response.status_code == 201, product_response.text
    product_id = product_response.json()["id"]

    db = next(inventory_test_env[0].app.dependency_overrides[get_db]())

    try:
        db.add_all([
            InventoryStockBalance(
                owner_id=admin.id,
                product_id=product_id,
                warehouse_id=wh1,
                quantity="12.500",
            ),
            InventoryStockBalance(
                owner_id=admin.id,
                product_id=product_id,
                warehouse_id=wh3,
                quantity="7.250",
            ),
        ])
        db.commit()
    finally:
        db.close()

    update_response = client.put(
        f"/api/inventory/products/{product_id}",
        json={
            **product_payload(100),
            "warehouse_id": wh2,
        },
    )

    assert update_response.status_code == 200, update_response.text
    updated = update_response.json()
    assert updated["warehouse_id"] == wh2

    list_response = client.get("/api/inventory/products")
    assert list_response.status_code == 200

    product = next(
        item for item in list_response.json()
        if item["id"] == product_id
    )
    assert product["warehouse_id"] == wh2

    db = next(inventory_test_env[0].app.dependency_overrides[get_db]())

    try:
        balances = (
            db.query(InventoryStockBalance)
            .filter(
                InventoryStockBalance.owner_id == admin.id,
                InventoryStockBalance.product_id == product_id,
            )
            .order_by(InventoryStockBalance.warehouse_id)
            .all()
        )

        by_warehouse = {
            balance.warehouse_id: balance.quantity
            for balance in balances
        }

        assert set(by_warehouse) == {wh1, wh2, wh3}
        assert float(by_warehouse[wh1]) == 12.500
        assert float(by_warehouse[wh2]) == 0.0
        assert float(by_warehouse[wh3]) == 7.250
    finally:
        db.close()
