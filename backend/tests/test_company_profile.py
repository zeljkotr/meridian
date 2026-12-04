from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.main import app
from app.database import get_db, engine
from app.api.deps import get_current_user
from app.models import Base, User
from app.models.company_profile import CompanyProfile


def test_company_profile_admin_and_user_access():
    assert engine.dialect.name == "postgresql", (
        f"PostgreSQL is mandatory; detected: {engine.dialect.name}"
    )

    connection = engine.connect()
    outer_transaction = connection.begin()

    Base.metadata.create_all(
        bind=connection,
        tables=[CompanyProfile.__table__],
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
            email="company-profile-admin@example.invalid",
            full_name="Company Profile Test Admin",
            hashed_password="not-a-real-password",
            is_active=True,
            is_superuser=True,
            role="admin",
        )
        regular_user = User(
            email="company-profile-user@example.invalid",
            full_name="Company Profile Test User",
            hashed_password="not-a-real-password",
            is_active=True,
            is_superuser=False,
            role="user",
        )
        db.add_all([admin, regular_user])
        db.commit()
        db.refresh(admin)
        db.refresh(regular_user)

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
            "legal_company_name": "MERIDIAN Test Company",
            "display_name": "MERIDIAN Test",
            "registration_tax_id": "TEST-123",
            "vat_number": "VAT-123",
            "business_email": "office@example.com",
            "phone_number": "+381 11 123456",
            "website": "https://example.com",
            "industry": "Software",
            "street_address": "Test Street 1",
            "city": "Belgrade",
            "postal_code": "11000",
            "country": "Serbia",
            "logo_url": "https://example.com/logo.png",
            "brand_name": "MERIDIAN",
            "document_footer_text": "MERIDIAN Test Footer",
        }

        # Administrator can save the shared company profile.
        response = client.put("/api/company-profile", json=payload)
        assert response.status_code == 200, response.text
        assert response.json()["legal_company_name"] == "MERIDIAN Test Company"

        # Saved data can be loaded again.
        response = client.get("/api/company-profile")
        assert response.status_code == 200, response.text
        assert response.json()["business_email"] == "office@example.com"
        assert response.json()["document_footer_text"] == "MERIDIAN Test Footer"

        # Invalid email and URL are rejected.
        invalid_email = {**payload, "business_email": "not-an-email"}
        response = client.put("/api/company-profile", json=invalid_email)
        assert response.status_code == 422, response.text

        invalid_url = {**payload, "website": "javascript:alert(1)"}
        response = client.put("/api/company-profile", json=invalid_url)
        assert response.status_code == 422, response.text

        # Regular user can read the shared profile.
        current_user["value"] = regular_user
        response = client.get("/api/company-profile")
        assert response.status_code == 200, response.text
        assert response.json()["legal_company_name"] == "MERIDIAN Test Company"

        # Regular user cannot modify the profile.
        response = client.put("/api/company-profile", json=payload)
        assert response.status_code == 403, response.text

    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(original_overrides)
        db.close()

        if outer_transaction.is_active:
            outer_transaction.rollback()

        connection.close()
