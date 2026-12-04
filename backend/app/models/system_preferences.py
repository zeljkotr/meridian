from sqlalchemy import Boolean, DateTime, Integer, func
from sqlalchemy.orm import mapped_column

from app.models.base import Base


class WorkspaceSystemPreferences(Base):
    __tablename__ = "workspace_system_preferences"

    id = mapped_column(Integer, primary_key=True, default=1)
    dashboard_summaries = mapped_column(Boolean, nullable=False, default=True)
    activity_indicators = mapped_column(Boolean, nullable=False, default=True)
    helpful_hints = mapped_column(Boolean, nullable=False, default=True)
    updated_at = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
