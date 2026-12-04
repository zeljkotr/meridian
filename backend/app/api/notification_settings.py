from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.deps import get_current_admin, get_current_user
from app.database import get_db
from app.models.notification_settings import WorkspaceNotificationSettings
from app.models.user import User


router = APIRouter(
    prefix="/notification-settings",
    tags=["Notification Settings"],
)


class NotificationSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email_new_incoming: bool
    email_task_assignments: bool
    email_invoice_activity: bool
    email_system_alerts: bool
    desktop_notifications: bool
    desktop_new_email: bool
    desktop_task_reminders: bool
    desktop_sound_alerts: bool
    delivery_preference: Literal[
        "Immediately", "Daily summary", "Weekly summary"
    ]
    quiet_hours_start: str = Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    quiet_hours_end: str = Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")


DEFAULTS = {
    "email_new_incoming": True,
    "email_task_assignments": True,
    "email_invoice_activity": True,
    "email_system_alerts": True,
    "desktop_notifications": True,
    "desktop_new_email": True,
    "desktop_task_reminders": True,
    "desktop_sound_alerts": False,
    "delivery_preference": "Immediately",
    "quiet_hours_start": "22:00",
    "quiet_hours_end": "07:00",
}


def serialize_settings(item):
    return {
        "id": item.id,
        "email_new_incoming": item.email_new_incoming,
        "email_task_assignments": item.email_task_assignments,
        "email_invoice_activity": item.email_invoice_activity,
        "email_system_alerts": item.email_system_alerts,
        "desktop_notifications": item.desktop_notifications,
        "desktop_new_email": item.desktop_new_email,
        "desktop_task_reminders": item.desktop_task_reminders,
        "desktop_sound_alerts": item.desktop_sound_alerts,
        "delivery_preference": item.delivery_preference,
        "quiet_hours_start": item.quiet_hours_start,
        "quiet_hours_end": item.quiet_hours_end,
        "updated_at": item.updated_at,
    }


@router.get("")
def read_notification_settings(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    item = db.query(WorkspaceNotificationSettings).filter(
        WorkspaceNotificationSettings.id == 1
    ).first()

    if item is None:
        return {"id": 1, **DEFAULTS, "updated_at": None}

    return serialize_settings(item)


@router.put("")
def update_notification_settings(
    payload: NotificationSettingsUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
):
    data = payload.model_dump()
    item = db.query(WorkspaceNotificationSettings).filter(
        WorkspaceNotificationSettings.id == 1
    ).first()

    if item is None:
        item = WorkspaceNotificationSettings(id=1)
        db.add(item)

    item.email_new_incoming = data["email_new_incoming"]
    item.email_task_assignments = data["email_task_assignments"]
    item.email_invoice_activity = data["email_invoice_activity"]
    item.email_system_alerts = data["email_system_alerts"]
    item.desktop_notifications = data["desktop_notifications"]
    item.desktop_new_email = data["desktop_new_email"]
    item.desktop_task_reminders = data["desktop_task_reminders"]
    item.desktop_sound_alerts = data["desktop_sound_alerts"]
    item.delivery_preference = data["delivery_preference"]
    item.quiet_hours_start = data["quiet_hours_start"]
    item.quiet_hours_end = data["quiet_hours_end"]

    db.commit()
    db.refresh(item)

    return serialize_settings(item)
