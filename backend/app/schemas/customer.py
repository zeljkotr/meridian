from pydantic import BaseModel, ConfigDict, Field


class CustomerData(BaseModel):
    model_config = ConfigDict(extra="allow")

    company: str = Field(default="", max_length=255)
    customer_type: str = Field(default="business", max_length=40)
    tax_id: str = Field(default="", max_length=100)
    registration_number: str = Field(default="", max_length=100)
    vat_number: str = Field(default="", max_length=100)
    email: str = Field(default="", max_length=255)
    phone: str = Field(default="", max_length=80)
    website: str = Field(default="", max_length=255)
    contact: str = Field(default="", max_length=255)
    contact_position: str = Field(default="", max_length=120)
    address: str = Field(default="", max_length=1000)
    billing_address: str = Field(default="", max_length=1000)
    shipping_address: str = Field(default="", max_length=1000)
    country: str = Field(default="", max_length=100)
    city: str = Field(default="", max_length=100)
    postal_code: str = Field(default="", max_length=30)
    currency: str = Field(default="RSD", min_length=3, max_length=3)
    payment_terms: str = Field(default="", max_length=120)
    tags: list[str] = Field(default_factory=list, max_length=30)


class CustomerCreate(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    status: str = Field(default="active", pattern="^(active|inactive|prospect)$")
    data: CustomerData = Field(default_factory=CustomerData)
    notes: str | None = Field(default=None, max_length=20000)


class CustomerUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    status: str | None = Field(default=None, pattern="^(active|inactive|prospect)$")
    data: CustomerData | None = None
    notes: str | None = Field(default=None, max_length=20000)
