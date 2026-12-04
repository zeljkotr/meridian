from sqlalchemy import Integer, String, DateTime, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class WorkspaceRegionalSettings(Base):
    __tablename__ = "workspace_regional_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    language: Mapped[str] = mapped_column(String(20), nullable=False, default="English")
    country: Mapped[str] = mapped_column(String(40), nullable=False, default="Serbia")
    timezone: Mapped[str] = mapped_column(String(64), nullable=False, default="Europe/Belgrade")
    date_format: Mapped[str] = mapped_column(String(20), nullable=False, default="DD.MM.YYYY")
    time_format: Mapped[str] = mapped_column(String(10), nullable=False, default="24-hour")
    first_day_of_week: Mapped[str] = mapped_column(String(10), nullable=False, default="Monday")
    decimal_separator: Mapped[str] = mapped_column(String(30), nullable=False, default="Comma (1.234,56)")
    thousands_separator: Mapped[str] = mapped_column(String(10), nullable=False, default="Dot")
    updated_at: Mapped[object] = mapped_column(
        DateTime(timezone=True), server_default=func.now(),
        onupdate=func.now(), nullable=False
    )
