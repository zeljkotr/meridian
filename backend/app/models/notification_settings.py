from sqlalchemy import Boolean, DateTime, Integer, String, func
from sqlalchemy.orm import mapped_column

from app.models.base import Base


class WorkspaceNotificationSettings(Base):
    __tablename__ = "workspace_notification_settings"

    id = mapped_column(Integer, primary_key=True, default=1)

    email_new_incoming = mapped_column(
        Boolean, nullable=False, default=True
    )
    email_task_assignments = mapped_column(
        Boolean, nullable=False, default=True
    )
    email_invoice_activity = mapped_column(
        Boolean, nullable=False, default=True
    )
    email_system_alerts = mapped_column(
        Boolean, nullable=False, default=True
    )

    desktop_notifications = mapped_column(
        Boolean, nullable=False, default=True
    )
    desktop_new_email = mapped_column(
        Boolean, nullable=False, default=True
    )
    desktop_task_reminders = mapped_column(
        Boolean, nullable=False, default=True
    )
    desktop_sound_alerts = mapped_column(
        Boolean, nullable=False, default=False
    )

    delivery_preference = mapped_column(
        String(30), nullable=False, default="Immediately"
    )
    quiet_hours_start = mapped_column(
        String(5), nullable=False, default="22:00"
    )
    quiet_hours_end = mapped_column(
        String(5), nullable=False, default="07:00"
    )

    updated_at = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
