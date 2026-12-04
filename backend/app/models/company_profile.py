from sqlalchemy import Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin


class CompanyProfile(TimestampMixin, Base):
    __tablename__ = "company_profiles"

    # One shared company profile per MERIDIAN workspace.
    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)

    legal_company_name: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    display_name: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    registration_tax_id: Mapped[str] = mapped_column(String(100), nullable=False, default="")
    vat_number: Mapped[str] = mapped_column(String(100), nullable=False, default="")
    business_email: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    phone_number: Mapped[str] = mapped_column(String(50), nullable=False, default="")
    website: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    industry: Mapped[str] = mapped_column(String(150), nullable=False, default="")

    street_address: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    city: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    postal_code: Mapped[str] = mapped_column(String(30), nullable=False, default="")
    country: Mapped[str] = mapped_column(String(120), nullable=False, default="")

    logo_url: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    brand_name: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    document_footer_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
