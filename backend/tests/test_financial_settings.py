from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.main import app
from app.database import get_db, engine
from app.api.deps import get_current_user
from app.models import Base, User
from app.models.financial_settings import WorkspaceFinancialSettings


def test_financial_settings_workspace_access_and_validation():
    assert engine.dialect.name == "postgresql", (
        f"PostgreSQL is mandatory; detected: {engine.dialect.name}"
    )

    connection = engine.connect()
    outer_transaction = connection.begin()
    Base.metadata.create_all(
        bind=connection,
        tables=[WorkspaceFinancialSettings.__table__],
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
    current_user = {}

    try:
        admin = User(
            email="financial-settings-admin@example.invalid",
            full_name="Financial Settings Admin",
            hashed_password="not-a-real-password",
            is_active=True,
            is_superuser=True,
            role="admin",
        )
        regular_user = User(
            email="financial-settings-user@example.invalid",
            full_name="Financial Settings User",
            hashed_password="not-a-real-password",
            is_active=True,
            is_superuser=False,
            role="user",
        )
        db.add_all([admin, regular_user])
        db.commit()

        current_user["value"] = admin

        def override_db():
            session = TestingSession()
            try:
                yield session
            finally:
                session.close()

        app.dependency_overrides[get_db] = override_db
        app.dependency_overrides[get_current_user] = (
            lambda: current_user["value"]
        )
        client = TestClient(app, raise_server_exceptions=True)

        payload = {
            "default_vat_rate": "20.00",
            "financial_year": "Calendar year",
            "accounting_method": "Accrual",
            "show_tax_breakdown": True,
            "include_payment_details": True,
            "enable_multi_currency_records": True,
        }

        response = client.put("/api/financial-settings", json=payload)
        assert response.status_code == 200, response.text
        assert float(response.json()["default_vat_rate"]) == 20.0

        response = client.get("/api/financial-settings")
        assert response.status_code == 200, response.text
        assert response.json()["accounting_method"] == "Accrual"
        assert response.json()["enable_multi_currency_records"] is True

        current_user["value"] = regular_user
        response = client.get("/api/financial-settings")
        assert response.status_code == 200, response.text
        assert response.json()["financial_year"] == "Calendar year"

        response = client.put("/api/financial-settings", json=payload)
        assert response.status_code == 403, response.text

        current_user["value"] = admin

        invalid_vat = {**payload, "default_vat_rate": "101"}
        response = client.put("/api/financial-settings", json=invalid_vat)
        assert response.status_code == 422, response.text

        invalid_method = {**payload, "accounting_method": "Hybrid"}
        response = client.put("/api/financial-settings", json=invalid_method)
        assert response.status_code == 422, response.text

        invalid_extra = {**payload, "unexpected": True}
        response = client.put("/api/financial-settings", json=invalid_extra)
        assert response.status_code == 422, response.text

    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(original_overrides)
        db.close()
        if outer_transaction.is_active:
            outer_transaction.rollback()
        connection.close()
