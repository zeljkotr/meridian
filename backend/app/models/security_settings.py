from sqlalchemy import Boolean, DateTime, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class WorkspaceSecuritySettings(Base):
    __tablename__ = "workspace_security_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)

    strong_password_policy: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )
    session_expiration: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )
    login_protection: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )
    two_factor_authentication: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )

    session_timeout: Mapped[str] = mapped_column(
        String(20), nullable=False, default="1 hour"
    )
    concurrent_sessions: Mapped[str] = mapped_column(
        String(40), nullable=False, default="Allow multiple sessions"
    )

    audit_log: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )
    login_history: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )
    administrator_alerts: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )

    updated_at: Mapped[object] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
