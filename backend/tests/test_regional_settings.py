from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.main import app
from app.database import get_db, engine
from app.api.deps import get_current_user
from app.models import Base, User
from app.models.regional_settings import WorkspaceRegionalSettings


def test_regional_settings_workspace_access_and_validation():
    assert engine.dialect.name == "postgresql", (
        f"PostgreSQL is mandatory; detected: {engine.dialect.name}"
    )

    connection = engine.connect()
    outer_transaction = connection.begin()

    Base.metadata.create_all(
        bind=connection,
        tables=[WorkspaceRegionalSettings.__table__],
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
            email="regional-admin@example.invalid",
            full_name="Regional Test Admin",
            hashed_password="not-a-real-password",
            is_active=True,
            is_superuser=True,
            role="admin",
        )
        regular_user = User(
            email="regional-user@example.invalid",
            full_name="Regional Test User",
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
            "language": "Serbian",
            "country": "Serbia",
            "timezone": "Europe/Belgrade",
            "date_format": "DD.MM.YYYY",
            "time_format": "24-hour",
            "first_day_of_week": "Monday",
            "decimal_separator": "Comma (1.234,56)",
            "thousands_separator": "Dot",
        }

        # Administrator can save workspace regional settings.
        response = client.put("/api/regional-settings", json=payload)
        assert response.status_code == 200, response.text
        assert response.json()["language"] == "Serbian"

        # Saved settings are available through GET.
        response = client.get("/api/regional-settings")
        assert response.status_code == 200, response.text
        assert response.json()["timezone"] == "Europe/Belgrade"
        assert response.json()["thousands_separator"] == "Dot"

        # A regular authenticated user can read workspace settings.
        current_user["value"] = regular_user
        response = client.get("/api/regional-settings")
        assert response.status_code == 200, response.text
        assert response.json()["language"] == "Serbian"

        # A regular user cannot modify workspace settings.
        response = client.put("/api/regional-settings", json=payload)
        assert response.status_code == 403, response.text

        current_user["value"] = admin

        # Decimal and thousands separators cannot be identical.
        invalid_separators = {
            **payload,
            "thousands_separator": "Comma",
        }
        response = client.put(
            "/api/regional-settings",
            json=invalid_separators,
        )
        assert response.status_code == 422, response.text

        # Unsupported language is rejected.
        invalid_language = {**payload, "language": "Spanish"}
        response = client.put(
            "/api/regional-settings",
            json=invalid_language,
        )
        assert response.status_code == 422, response.text

        # Unknown fields are rejected.
        invalid_extra = {**payload, "unsupported_option": True}
        response = client.put(
            "/api/regional-settings",
            json=invalid_extra,
        )
        assert response.status_code == 422, response.text

    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(original_overrides)
        db.close()

        if outer_transaction.is_active:
            outer_transaction.rollback()

        connection.close()
