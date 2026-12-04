import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.main import app
from app.database import get_db, engine
from app.api.deps import get_current_user
from app.models import Base, User
from app.models.inventory import InventoryProduct
from app.models.supplier import InventorySupplier, InventoryProductSupplier


@pytest.fixture
def supplier_test_env():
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
            InventorySupplier.__table__,
            InventoryProductSupplier.__table__,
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
            email="supplier-test-admin@example.com",
            full_name="Supplier Test Admin",
            hashed_password="not-a-real-password",
            is_active=True,
            is_superuser=True,
            role="admin",
        )
        other_user = User(
            email="supplier-test-other@example.com",
            full_name="Supplier Test Other",
            hashed_password="not-a-real-password",
            is_active=True,
            is_superuser=False,
            role="user",
        )
        db.add_all([admin, other_user])
        db.commit()
        db.refresh(admin)
        db.refresh(other_user)

        foreign_supplier = InventorySupplier(
            owner_id=other_user.id,
            name="Foreign Supplier",
            payment_terms_days=15,
            is_active=True,
        )
        db.add(foreign_supplier)
        db.commit()
        db.refresh(foreign_supplier)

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
        yield client, admin, other_user, foreign_supplier, active_user

    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(original_overrides)
        db.close()

        if outer_transaction.is_active:
            outer_transaction.rollback()

        connection.close()


def supplier_payload(name="Test Supplier"):
    return {
        "name": name,
        "contact_person": "Test Contact",
        "email": "supplier@example.com",
        "phone": "+381111111",
        "website": "https://example.com",
        "tax_id": "TAX-TEST-001",
        "address": "Test Street 1",
        "city": "Belgrade",
        "country": "Serbia",
        "payment_terms_days": 30,
        "notes": "Supplier API test",
    }


def create_product(client):
    response = client.post(
        "/api/inventory/products",
        json={
            "sku": "SUPPLIER-TEST-001",
            "name": "Supplier Test Product",
            "category": "Test",
            "description": "Product for supplier API tests",
            "unit": "pcs",
            "unit_cost": "12.50",
            "reorder_level": "5",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_supplier_crud_search_and_deactivation(supplier_test_env):
    client, _, _, _, _ = supplier_test_env

    create_response = client.post(
        "/api/inventory/suppliers",
        json=supplier_payload("Alpha Components"),
    )
    assert create_response.status_code == 201, create_response.text
    supplier = create_response.json()
    supplier_id = supplier["id"]

    assert supplier["name"] == "Alpha Components"
    assert supplier["is_active"] is True
    assert supplier["payment_terms_days"] == 30

    list_response = client.get(
        "/api/inventory/suppliers",
        params={"search": "Alpha"},
    )
    assert list_response.status_code == 200
    assert [item["id"] for item in list_response.json()] == [supplier_id]

    update_data = supplier_payload("Alpha Components Updated")
    update_data["payment_terms_days"] = 45
    update_data["is_active"] = True

    update_response = client.put(
        f"/api/inventory/suppliers/{supplier_id}",
        json=update_data,
    )
    assert update_response.status_code == 200, update_response.text
    assert update_response.json()["name"] == "Alpha Components Updated"
    assert update_response.json()["payment_terms_days"] == 45

    delete_response = client.delete(
        f"/api/inventory/suppliers/{supplier_id}"
    )
    assert delete_response.status_code == 200
    assert delete_response.json()["is_active"] is False

    active_list = client.get("/api/inventory/suppliers")
    assert supplier_id not in {
        item["id"] for item in active_list.json()
    }

    all_list = client.get(
        "/api/inventory/suppliers",
        params={"include_inactive": True},
    )
    assert supplier_id in {
        item["id"] for item in all_list.json()
    }


def test_product_supplier_relations_and_preferred_supplier(supplier_test_env):
    client, _, _, _, _ = supplier_test_env
    product_id = create_product(client)

    supplier_ids = []
    for name in ("Supplier One", "Supplier Two"):
        response = client.post(
            "/api/inventory/suppliers",
            json=supplier_payload(name),
        )
        assert response.status_code == 201, response.text
        supplier_ids.append(response.json()["id"])

    first_response = client.post(
        f"/api/inventory/products/{product_id}/suppliers",
        json={
            "supplier_id": supplier_ids[0],
            "supplier_sku": "SUP-001",
            "purchase_price": "9.7500",
            "currency": "rsd",
            "minimum_order_quantity": "10",
            "lead_time_days": 5,
            "is_preferred": True,
        },
    )
    assert first_response.status_code == 201, first_response.text
    first_relation = first_response.json()

    assert first_relation["currency"] == "RSD"
    assert first_relation["is_preferred"] is True
    assert first_relation["purchase_price"] == pytest.approx(9.75)

    second_response = client.post(
        f"/api/inventory/products/{product_id}/suppliers",
        json={
            "supplier_id": supplier_ids[1],
            "purchase_price": "11.25",
            "currency": "EUR",
            "minimum_order_quantity": "5",
            "lead_time_days": 8,
            "is_preferred": True,
        },
    )
    assert second_response.status_code == 201, second_response.text
    second_relation = second_response.json()

    assert second_relation["is_preferred"] is True

    list_response = client.get(
        f"/api/inventory/products/{product_id}/suppliers"
    )
    assert list_response.status_code == 200
    relations = list_response.json()
    assert len(relations) == 2

    preferred = [item for item in relations if item["is_preferred"]]
    assert len(preferred) == 1
    assert preferred[0]["supplier_id"] == supplier_ids[1]

    update_response = client.put(
        f"/api/inventory/products/{product_id}/suppliers/{first_relation['id']}",
        json={
            "supplier_sku": "SUP-001-UPDATED",
            "purchase_price": "8.50",
            "currency": "usd",
            "minimum_order_quantity": "12",
            "lead_time_days": 3,
            "is_preferred": True,
            "notes": "Updated supplier terms",
        },
    )
    assert update_response.status_code == 200, update_response.text
    updated = update_response.json()
    assert updated["currency"] == "USD"
    assert updated["is_preferred"] is True
    assert updated["supplier_sku"] == "SUP-001-UPDATED"

    relations = client.get(
        f"/api/inventory/products/{product_id}/suppliers"
    ).json()
    assert sum(item["is_preferred"] for item in relations) == 1
    assert next(
        item for item in relations
        if item["supplier_id"] == supplier_ids[0]
    )["is_preferred"] is True

    remove_response = client.delete(
        f"/api/inventory/products/{product_id}/suppliers/{second_relation['id']}"
    )
    assert remove_response.status_code == 200
    assert remove_response.json()["success"] is True

    remaining = client.get(
        f"/api/inventory/products/{product_id}/suppliers"
    ).json()
    assert len(remaining) == 1
    assert remaining[0]["supplier_id"] == supplier_ids[0]


def test_supplier_owner_isolation(supplier_test_env):
    client, admin, other_user, foreign_supplier, active_user = supplier_test_env

    product_id = create_product(client)

    # A supplier owned by another user must not be visible.
    response = client.get(
        f"/api/inventory/suppliers/{foreign_supplier.id}"
    )
    assert response.status_code == 404

    # Nor can it be assigned to this user's product.
    response = client.post(
        f"/api/inventory/products/{product_id}/suppliers",
        json={"supplier_id": foreign_supplier.id},
    )
    assert response.status_code == 404

    # The other user cannot access the first user's product.
    active_user["user"] = other_user
    response = client.get(
        f"/api/inventory/products/{product_id}/suppliers"
    )
    assert response.status_code == 404

    # Restore the fixture user for any remaining client activity.
    active_user["user"] = admin
