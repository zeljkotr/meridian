from sqlalchemy import Boolean, DateTime, Integer, Numeric, String, func
from sqlalchemy.orm import mapped_column

from app.models.base import Base


class WorkspaceFinancialSettings(Base):
    __tablename__ = "workspace_financial_settings"

    id = mapped_column(Integer, primary_key=True, default=1)
    default_vat_rate = mapped_column(
        Numeric(5, 2), nullable=False, default=20.00
    )
    financial_year = mapped_column(
        String(30), nullable=False, default="Calendar year"
    )
    accounting_method = mapped_column(
        String(20), nullable=False, default="Accrual"
    )
    show_tax_breakdown = mapped_column(
        Boolean, nullable=False, default=True
    )
    include_payment_details = mapped_column(
        Boolean, nullable=False, default=True
    )
    enable_multi_currency_records = mapped_column(
        Boolean, nullable=False, default=True
    )
    updated_at = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
