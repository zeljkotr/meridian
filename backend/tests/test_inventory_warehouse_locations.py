import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.main import app
from app.database import get_db, engine
from app.api.deps import get_current_user
from app.models import Base, User
from app.models.inventory import (
    InventoryWarehouse,
    InventoryWarehouseZone,
    InventoryWarehouseBin,
)


@pytest.fixture
def warehouse_locations_env():
    assert engine.dialect.name == "postgresql", (
        f"PostgreSQL is mandatory; detected: {engine.dialect.name}"
    )

    connection = engine.connect()
    outer_transaction = connection.begin()

    Base.metadata.create_all(
        bind=connection,
        tables=[
            User.__table__,
            InventoryWarehouse.__table__,
            InventoryWarehouseZone.__table__,
            InventoryWarehouseBin.__table__,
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
        suffix = uuid.uuid4().hex

        admin = User(
            email=f"locations-admin-{suffix}@example.com",
            full_name="Locations Test Admin",
            hashed_password="not-a-real-password",
            is_active=True,
            is_superuser=True,
            role="admin",
        )
        other_user = User(
            email=f"locations-other-{suffix}@example.com",
            full_name="Locations Test Other",
            hashed_password="not-a-real-password",
            is_active=True,
            is_superuser=False,
            role="user",
        )

        db.add_all([admin, other_user])
        db.flush()

        warehouse = InventoryWarehouse(
            owner_id=admin.id,
            code=f"WH-{suffix[:12]}",
            name="Locations Test Warehouse",
            location="Test Location",
            is_active=True,
        )
        foreign_warehouse = InventoryWarehouse(
            owner_id=other_user.id,
            code=f"FWH-{suffix[:12]}",
            name="Foreign Test Warehouse",
            is_active=True,
        )

        db.add_all([warehouse, foreign_warehouse])
        db.flush()

        foreign_zone = InventoryWarehouseZone(
            owner_id=other_user.id,
            warehouse_id=foreign_warehouse.id,
            code="FOREIGN-ZONE",
            name="Foreign Zone",
            is_active=True,
        )
        db.add(foreign_zone)
        db.flush()

        foreign_bin = InventoryWarehouseBin(
            owner_id=other_user.id,
            warehouse_id=foreign_warehouse.id,
            zone_id=foreign_zone.id,
            code="FOREIGN-BIN",
            name="Foreign Bin",
            is_active=True,
        )
        db.add(foreign_bin)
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

        yield (
            client,
            admin,
            other_user,
            warehouse,
            foreign_warehouse,
            foreign_zone,
            foreign_bin,
        )

    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(original_overrides)

        db.close()

        if outer_transaction.is_active:
            outer_transaction.rollback()

        connection.close()


def zone_payload(code="ZONE-01", name="Test Zone"):
    return {
        "code": code,
        "name": name,
        "description": "Warehouse zone test",
    }


def bin_payload(code="BIN-01", name="Test Bin"):
    return {
        "code": code,
        "name": name,
        "description": "Warehouse bin test",
    }


def create_zone(client, warehouse_id, code="ZONE-01"):
    response = client.post(
        f"/api/inventory/warehouses/{warehouse_id}/zones",
        json=zone_payload(code=code),
    )
    assert response.status_code == 201, response.text
    return response.json()


def create_bin(client, warehouse_id, zone_id, code="BIN-01"):
    response = client.post(
        f"/api/inventory/warehouses/{warehouse_id}/zones/{zone_id}/bins",
        json=bin_payload(code=code),
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_warehouse_zone_crud_duplicates_and_owner_isolation(
    warehouse_locations_env,
):
    (
        client,
        _,
        _,
        warehouse,
        foreign_warehouse,
        foreign_zone,
        _,
    ) = warehouse_locations_env

    warehouse_id = warehouse.id

    zone = create_zone(
        client, warehouse_id, "ZONE-A"
    )
    zone_id = zone["id"]

    assert zone["name"] == "Test Zone"
    assert zone["is_active"] is True

    list_response = client.get(
        f"/api/inventory/warehouses/{warehouse_id}/zones"
    )
    assert list_response.status_code == 200
    assert zone_id in {
        item["id"] for item in list_response.json()
    }

    duplicate_response = client.post(
        f"/api/inventory/warehouses/{warehouse_id}/zones",
        json=zone_payload("ZONE-A", "Duplicate Zone"),
    )
    assert duplicate_response.status_code == 409

    update_response = client.put(
        f"/api/inventory/warehouses/{warehouse_id}/zones/{zone_id}",
        json=zone_payload("ZONE-A-UPDATED", "Updated Zone"),
    )
    assert update_response.status_code == 200, update_response.text
    assert update_response.json()["code"] == "ZONE-A-UPDATED"
    assert update_response.json()["name"] == "Updated Zone"

    create_zone(client, warehouse_id, "ZONE-B")

    duplicate_update = client.put(
        f"/api/inventory/warehouses/{warehouse_id}/zones/{zone_id}",
        json=zone_payload("ZONE-B", "Conflicting Zone"),
    )
    assert duplicate_update.status_code == 409

    foreign_list = client.get(
        f"/api/inventory/warehouses/{foreign_warehouse.id}/zones"
    )
    assert foreign_list.status_code == 404

    foreign_update = client.put(
        f"/api/inventory/warehouses/{foreign_warehouse.id}/zones/{foreign_zone.id}",
        json=zone_payload("HACKED", "Unauthorized Update"),
    )
    assert foreign_update.status_code == 404

    foreign_delete = client.delete(
        f"/api/inventory/warehouses/{foreign_warehouse.id}/zones/{foreign_zone.id}"
    )
    assert foreign_delete.status_code == 404

    own_warehouse_foreign_zone = client.put(
        f"/api/inventory/warehouses/{warehouse_id}/zones/{foreign_zone.id}",
        json=zone_payload("HACKED", "Unauthorized Zone"),
    )
    assert own_warehouse_foreign_zone.status_code == 404

    delete_response = client.delete(
        f"/api/inventory/warehouses/{warehouse_id}/zones/{zone_id}"
    )
    assert delete_response.status_code == 200
    assert delete_response.json()["success"] is True

    active_list = client.get(
        f"/api/inventory/warehouses/{warehouse_id}/zones"
    )
    assert active_list.status_code == 200
    assert zone_id not in {
        item["id"] for item in active_list.json()
    }


def test_warehouse_bin_crud_filtering_duplicates_and_owner_isolation(
    warehouse_locations_env,
):
    (
        client,
        _,
        _,
        warehouse,
        foreign_warehouse,
        foreign_zone,
        foreign_bin,
    ) = warehouse_locations_env

    warehouse_id = warehouse.id

    zone_one = create_zone(client, warehouse_id, "BIN-ZONE-1")
    zone_two = create_zone(client, warehouse_id, "BIN-ZONE-2")

    zone_one_id = zone_one["id"]
    zone_two_id = zone_two["id"]

    bin_item = create_bin(
        client, warehouse_id, zone_one_id, "BIN-A"
    )
    bin_id = bin_item["id"]

    assert bin_item["name"] == "Test Bin"
    assert bin_item["is_active"] is True

    second_bin = create_bin(
        client, warehouse_id, zone_one_id, "BIN-B"
    )

    other_zone_bin = create_bin(
        client, warehouse_id, zone_two_id, "BIN-C"
    )

    all_bins = client.get(
        f"/api/inventory/warehouses/{warehouse_id}/bins"
    )
    assert all_bins.status_code == 200
    assert {
        item["id"] for item in all_bins.json()
    } == {bin_id, second_bin["id"], other_zone_bin["id"]}

    filtered_bins = client.get(
        f"/api/inventory/warehouses/{warehouse_id}/bins",
        params={"zone_id": zone_one_id},
    )
    assert filtered_bins.status_code == 200
    assert {
        item["id"] for item in filtered_bins.json()
    } == {bin_id, second_bin["id"]}

    duplicate_response = client.post(
        f"/api/inventory/warehouses/{warehouse_id}/zones/{zone_one_id}/bins",
        json=bin_payload("BIN-A", "Duplicate Bin"),
    )
    assert duplicate_response.status_code == 409

    update_response = client.put(
        f"/api/inventory/warehouses/{warehouse_id}/zones/{zone_one_id}/bins/{bin_id}",
        json=bin_payload("BIN-A-UPDATED", "Updated Bin"),
    )
    assert update_response.status_code == 200, update_response.text
    assert update_response.json()["code"] == "BIN-A-UPDATED"
    assert update_response.json()["name"] == "Updated Bin"

    duplicate_update = client.put(
        f"/api/inventory/warehouses/{warehouse_id}/zones/{zone_one_id}/bins/{bin_id}",
        json=bin_payload("BIN-B", "Conflicting Bin"),
    )
    assert duplicate_update.status_code == 409

    wrong_zone_update = client.put(
        f"/api/inventory/warehouses/{warehouse_id}/zones/{zone_two_id}/bins/{bin_id}",
        json=bin_payload("HACKED", "Wrong Zone"),
    )
    assert wrong_zone_update.status_code == 404

    foreign_bins = client.get(
        f"/api/inventory/warehouses/{foreign_warehouse.id}/bins"
    )
    assert foreign_bins.status_code == 404

    foreign_bin_update = client.put(
        f"/api/inventory/warehouses/{foreign_warehouse.id}/zones/{foreign_zone.id}/bins/{foreign_bin.id}",
        json=bin_payload("HACKED", "Unauthorized Bin"),
    )
    assert foreign_bin_update.status_code == 404

    foreign_bin_delete = client.delete(
        f"/api/inventory/warehouses/{foreign_warehouse.id}/zones/{foreign_zone.id}/bins/{foreign_bin.id}"
    )
    assert foreign_bin_delete.status_code == 404

    delete_response = client.delete(
        f"/api/inventory/warehouses/{warehouse_id}/zones/{zone_one_id}/bins/{bin_id}"
    )
    assert delete_response.status_code == 200
    assert delete_response.json()["success"] is True

    remaining_bins = client.get(
        f"/api/inventory/warehouses/{warehouse_id}/bins",
        params={"zone_id": zone_one_id},
    )
    assert remaining_bins.status_code == 200
    assert bin_id not in {
        item["id"] for item in remaining_bins.json()
    }


def test_warehouse_zone_and_bin_validation(warehouse_locations_env):
    client, _, _, warehouse, _, _, _ = warehouse_locations_env
    warehouse_id = warehouse.id

    invalid_zone_payloads = [
        {"code": "", "name": "Invalid Zone"},
        {"code": "INVALID", "name": ""},
        {"code": "X" * 51, "name": "Invalid Zone"},
        {"code": "INVALID", "name": "X" * 161},
    ]

    for payload in invalid_zone_payloads:
        response = client.post(
            f"/api/inventory/warehouses/{warehouse_id}/zones",
            json=payload,
        )
        assert response.status_code == 422, response.text

    zone = create_zone(client, warehouse_id, "VALIDATION-ZONE")
    zone_id = zone["id"]

    invalid_bin_payloads = [
        {"code": "", "name": "Invalid Bin"},
        {"code": "INVALID", "name": ""},
        {"code": "X" * 51, "name": "Invalid Bin"},
        {"code": "INVALID", "name": "X" * 161},
    ]

    for payload in invalid_bin_payloads:
        response = client.post(
            f"/api/inventory/warehouses/{warehouse_id}/zones/{zone_id}/bins",
            json=payload,
        )
        assert response.status_code == 422, response.text

    invalid_zone_filter = client.get(
        f"/api/inventory/warehouses/{warehouse_id}/bins",
        params={"zone_id": 0},
    )
    assert invalid_zone_filter.status_code == 422

    missing_zone = client.get(
        f"/api/inventory/warehouses/{warehouse_id}/bins",
        params={"zone_id": 999999999},
    )
    assert missing_zone.status_code == 404


def test_deactivating_zone_also_deactivates_all_its_bins(
    warehouse_locations_env,
):
    client, _, _, warehouse, _, _, _ = warehouse_locations_env
    warehouse_id = warehouse.id

    zone = create_zone(client, warehouse_id, "DEACTIVATION-ZONE")
    zone_id = zone["id"]

    first_bin = create_bin(
        client, warehouse_id, zone_id, "DEACTIVATION-BIN-1"
    )
    second_bin = create_bin(
        client, warehouse_id, zone_id, "DEACTIVATION-BIN-2"
    )

    before = client.get(
        f"/api/inventory/warehouses/{warehouse_id}/bins",
        params={"zone_id": zone_id},
    )
    assert before.status_code == 200
    assert len(before.json()) == 2

    response = client.delete(
        f"/api/inventory/warehouses/{warehouse_id}/zones/{zone_id}"
    )
    assert response.status_code == 200
    assert response.json()["success"] is True

    assert response.json()["id"] == zone_id

    zones_after = client.get(
        f"/api/inventory/warehouses/{warehouse_id}/zones"
    )
    assert zones_after.status_code == 200
    assert zone_id not in {
        item["id"] for item in zones_after.json()
    }

    bins_after = client.get(
        f"/api/inventory/warehouses/{warehouse_id}/bins"
    )
    assert bins_after.status_code == 200

    active_bin_ids = {
        item["id"] for item in bins_after.json()
    }

    assert first_bin["id"] not in active_bin_ids
    assert second_bin["id"] not in active_bin_ids

    filtered_after = client.get(
        f"/api/inventory/warehouses/{warehouse_id}/bins",
        params={"zone_id": zone_id},
    )
    assert filtered_after.status_code == 404
