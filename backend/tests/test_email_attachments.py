import base64
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.api.deps import get_current_user
from app.api import email as email_api
from app.database import engine, get_db
from app.main import app
from app.models import Base, User
from app.models.email_account import EmailAccount
from app.models.email_folder_item import EmailFolderItem


@pytest.fixture
def email_test_env():
    assert engine.dialect.name == "postgresql", (
        f"PostgreSQL is mandatory; detected: {engine.dialect.name}"
    )

    connection = engine.connect()
    outer_transaction = connection.begin()

    Base.metadata.create_all(
        bind=connection,
        tables=[
            EmailAccount.__table__,
            EmailFolderItem.__table__,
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
    current_user = {}

    try:
        admin = User(
            email=f"email-admin-{uuid4().hex}@example.invalid",
            full_name="Email Test Admin",
            hashed_password="not-a-real-password",
            is_active=True,
            is_superuser=True,
            role="admin",
        )
        other_user = User(
            email=f"email-user-{uuid4().hex}@example.invalid",
            full_name="Email Test User",
            hashed_password="not-a-real-password",
            is_active=True,
            is_superuser=True,
            role="admin",
        )
        db.add_all([admin, other_user])
        db.commit()
        db.refresh(admin)
        db.refresh(other_user)

        account = EmailAccount(
            user_id=admin.id,
            provider="test",
            email_address=f"admin-{uuid4().hex}@example.invalid",
            display_name="Email Test",
            imap_host="127.0.0.1",
            imap_port=993,
            imap_ssl=True,
            smtp_host="127.0.0.1",
            smtp_port=587,
            smtp_ssl=False,
            smtp_starttls=True,
            mailbox="INBOX",
            encrypted_password="test-only",
            is_active=True,
            connection_status="untested",
        )
        db.add(account)
        db.commit()
        db.refresh(account)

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
        yield client, admin, other_user, account, current_user, TestingSession
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(original_overrides)
        db.close()

        if outer_transaction.is_active:
            outer_transaction.rollback()

        connection.close()


def attachment_payload(filename, content):
    return {
        "filename": filename,
        "content_type": "text/plain",
        "content_base64": base64.b64encode(content).decode(),
    }


def attachment_path(storage_key):
    return (
        Path(__file__).resolve().parents[2]
        / "data"
        / "mail-profile"
        / "attachments"
        / Path(storage_key)
    )


def test_draft_attachment_update_removes_old_file_after_commit(
    email_test_env,
):
    client, _, _, account, _, _ = email_test_env

    first = client.post(
        "/api/email/folders/drafts",
        json={
            "to": "first@example.invalid",
            "subject": "Attachment lifecycle",
            "body": "First version",
            "attachments": [
                attachment_payload("old.txt", b"old attachment"),
            ],
        },
    )
    assert first.status_code == 200, first.text

    draft = first.json()
    old_key = draft["attachments"][0]["storage_key"]
    old_path = attachment_path(old_key)
    assert old_path.is_file()

    second = client.post(
        "/api/email/folders/drafts",
        json={
            "id": draft["id"],
            "to": "first@example.invalid",
            "subject": "Attachment lifecycle",
            "body": "Updated version",
            "attachments": [
                attachment_payload("new.txt", b"new attachment"),
            ],
        },
    )
    assert second.status_code == 200, second.text

    updated = second.json()
    new_key = updated["attachments"][0]["storage_key"]
    new_path = attachment_path(new_key)

    assert new_key != old_key
    assert new_path.is_file()
    assert not old_path.exists()


def test_draft_attachment_update_keeps_referenced_file(email_test_env):
    client, _, _, account, _, _ = email_test_env

    first = client.post(
        "/api/email/folders/drafts",
        json={
            "subject": "Keep attachment",
            "body": "Initial",
            "attachments": [
                attachment_payload("keep.txt", b"keep me"),
            ],
        },
    )
    assert first.status_code == 200, first.text

    draft = first.json()
    storage_key = draft["attachments"][0]["storage_key"]
    stored_path = attachment_path(storage_key)
    assert stored_path.is_file()

    second = client.post(
        "/api/email/folders/drafts",
        json={
            "id": draft["id"],
            "subject": "Keep attachment",
            "body": "Updated",
            "attachments": [draft["attachments"][0]],
        },
    )
    assert second.status_code == 200, second.text
    assert second.json()["attachments"][0]["storage_key"] == storage_key
    assert stored_path.is_file()


def test_trash_delete_removes_physical_attachment(email_test_env):
    client, admin, _, account, _, TestingSession = email_test_env

    storage_key = (
        f"{admin.id}/{account.id}/trash-{uuid4().hex}.bin"
    )
    stored_path = attachment_path(storage_key)
    stored_path.parent.mkdir(parents=True, exist_ok=True)
    stored_path.write_bytes(b"trash attachment")

    db = TestingSession()
    try:
        item = EmailFolderItem(
            owner_id=admin.id,
            account_id=account.id,
            folder="trash",
            message={
                "subject": "Trash attachment",
                "attachments": [{
                    "filename": "trash.txt",
                    "content_type": "text/plain",
                    "size": 17,
                    "storage_key": storage_key,
                }],
            },
        )
        db.add(item)
        db.commit()
        db.refresh(item)
        item_id = item.id
    finally:
        db.close()

    assert stored_path.is_file()

    response = client.delete(f"/api/email/folders/items/{item_id}")
    assert response.status_code == 200, response.text
    assert response.json() == {"status": "deleted"}
    assert not stored_path.exists()


def test_attachment_cannot_be_downloaded_by_other_user(email_test_env):
    client, admin, other_user, account, current_user, TestingSession = (
        email_test_env
    )

    storage_key = (
        f"{admin.id}/{account.id}/private-{uuid4().hex}.bin"
    )
    stored_path = attachment_path(storage_key)
    stored_path.parent.mkdir(parents=True, exist_ok=True)
    stored_path.write_bytes(b"private attachment")

    db = TestingSession()
    try:
        item = EmailFolderItem(
            owner_id=admin.id,
            account_id=account.id,
            folder="drafts",
            message={
                "subject": "Private",
                "attachments": [{
                    "filename": "private.txt",
                    "content_type": "text/plain",
                    "size": 18,
                    "storage_key": storage_key,
                }],
            },
        )
        db.add(item)
        db.commit()
        db.refresh(item)
        item_id = item.id
    finally:
        db.close()

    current_user["value"] = other_user

    response = client.get(
        f"/api/email/folders/items/{item_id}/attachments/0"
    )
    assert response.status_code == 404
    assert stored_path.is_file()


def test_local_email_folder_lifecycle(email_test_env):
    client, _, _, _, _, _ = email_test_env

    draft_response = client.post(
        "/api/email/folders/drafts",
        json={
            "to": "lifecycle@example.invalid",
            "subject": "Folder lifecycle",
            "body": "Lifecycle test",
            "attachments": [],
        },
    )
    assert draft_response.status_code == 200, draft_response.text

    draft = draft_response.json()
    item_id = draft["id"]
    assert draft["folder"] == "drafts"

    drafts = client.get("/api/email/folders/drafts")
    assert drafts.status_code == 200, drafts.text
    assert any(item["id"] == item_id for item in drafts.json()["items"])

    sent = client.patch(
        f"/api/email/folders/items/{item_id}",
        json={"folder": "sent"},
    )
    assert sent.status_code == 200, sent.text
    assert sent.json()["folder"] == "sent"

    sent_list = client.get("/api/email/folders/sent")
    assert sent_list.status_code == 200, sent_list.text
    assert any(item["id"] == item_id for item in sent_list.json()["items"])

    trash = client.patch(
        f"/api/email/folders/items/{item_id}",
        json={"folder": "trash"},
    )
    assert trash.status_code == 200, trash.text
    assert trash.json()["folder"] == "trash"

    trash_list = client.get("/api/email/folders/trash")
    assert trash_list.status_code == 200, trash_list.text
    assert any(item["id"] == item_id for item in trash_list.json()["items"])

    deleted = client.delete(f"/api/email/folders/items/{item_id}")
    assert deleted.status_code == 200, deleted.text
    assert deleted.json() == {"status": "deleted"}

    trash_after_delete = client.get("/api/email/folders/trash")
    assert trash_after_delete.status_code == 200, trash_after_delete.text
    assert not any(
        item["id"] == item_id
        for item in trash_after_delete.json()["items"]
    )


def test_inbox_search_uses_from_to_subject_criteria(email_test_env, monkeypatch):
    client, _, _, _, _, _ = email_test_env
    captured = {}

    class FakeIMAP:
        def select(self, mailbox, readonly=True):
            assert mailbox == "INBOX"
            assert readonly is True
            return "OK", [b"2"]

        def uid(self, command, *args):
            if command == "search":
                criteria = args[-1]
                if criteria == "UNSEEN":
                    captured["unseen_criteria"] = criteria
                    return "OK", [b"102"]
                captured["criteria"] = criteria
                return "OK", [b"101 102"]

            if command == "fetch":
                uid = args[0]
                raw = (
                    b"From: alice@example.invalid\\r\\n"
                    b"To: admin@example.invalid\\r\\n"
                    b"Subject: Search result " + uid + b"\\r\\n"
                    b"Date: Wed, 26 Nov 2026 10:00:00 +0000\\r\\n"
                    b"\\r\\nMessage body"
                )
                return "OK", [(b"BODY[HEADER]", raw)]

            raise AssertionError(f"Unexpected IMAP command: {command}")

        def logout(self):
            return "BYE", [b"Logged out"]

    monkeypatch.setattr(email_api, "open_imap", lambda account: FakeIMAP())

    response = client.get(
        "/api/email/inbox",
        params={"limit": 100, "q": "alice@example.invalid"},
    )

    assert response.status_code == 200, response.text
    data = response.json()
    assert data["count"] == 2
    assert len(data["items"]) == 2
    status_by_uid = {item["uid"]: item["is_read"] for item in data["items"]}
    assert status_by_uid == {"101": True, "102": False}
    assert captured["unseen_criteria"] == "UNSEEN"
    assert 'FROM "alice@example.invalid"' in captured["criteria"]
    assert 'TO "alice@example.invalid"' in captured["criteria"]
    assert 'SUBJECT "alice@example.invalid"' in captured["criteria"]


def test_opening_email_marks_message_as_read(email_test_env, monkeypatch):
    captured = {}

    class FakeIMAP:
        def select(self, mailbox, readonly=True):
            captured["mailbox"] = mailbox
            captured["readonly"] = readonly
            return "OK", [b"1"]

        def uid(self, command, *args):
            if command == "fetch":
                captured["fetch"] = args
                raw = (
                    b"From: alice@example.invalid\r\n"
                    b"To: admin@example.invalid\r\n"
                    b"Subject: Read status test\r\n"
                    b"Content-Type: text/plain; charset=utf-8\r\n"
                    b"\r\n"
                    b"Test message body"
                )
                return "OK", [(b"BODY[]", raw)]

            if command == "store":
                captured["store"] = args
                return "OK", [b"UID STORE completed"]

            raise AssertionError(f"Unexpected IMAP command: {command}")

        def logout(self):
            return "BYE", [b"Logged out"]

    monkeypatch.setattr(email_api, "open_imap", lambda account: FakeIMAP())

    client, _, _, _, _, _ = email_test_env
    response = client.get("/api/email/message/123")

    assert response.status_code == 200, response.text
    assert response.json()["uid"] == "123"
    assert captured["mailbox"] == "INBOX"
    assert captured["readonly"] is False
    assert captured["fetch"] == ("123", "(BODY.PEEK[])")
    assert captured["store"] == ("123", "+FLAGS.SILENT", r"(\Seen)")


def test_manual_email_read_status_updates_imap_flags(email_test_env, monkeypatch):
    captured = []

    class FakeIMAP:
        def select(self, mailbox, readonly=True):
            captured.append(("select", mailbox, readonly))
            return "OK", [b"1"]

        def uid(self, command, *args):
            captured.append((command, *args))
            return "OK", [b"UID STORE completed"]

        def logout(self):
            return "BYE", [b"Logged out"]

    monkeypatch.setattr(email_api, "open_imap", lambda account: FakeIMAP())

    client, _, _, _, _, _ = email_test_env

    for is_read, expected_operation in (
        (True, "+FLAGS.SILENT"),
        (False, "-FLAGS.SILENT"),
    ):
        response = client.post(
            "/api/email/message/123/read-status",
            json={"is_read": is_read},
        )

        assert response.status_code == 200, response.text
        assert response.json() == {"uid": "123", "is_read": is_read}
        assert ("select", "INBOX", False) in captured
        assert ("store", "123", expected_operation, r"(\Seen)") in captured
