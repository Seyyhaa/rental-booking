from datetime import timedelta
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field, model_validator


class Range(BaseModel):
    start: AwareDatetime
    end: AwareDatetime

    @model_validator(mode="after")
    def valid_range(self):
        if not timedelta(0) < self.end - self.start <= timedelta(days=365):
            raise ValueError("Rental ranges must be positive and at most 365 days")
        return self


class Create(Range):
    bike_id: str = Field(min_length=1, max_length=64)
    payment_method: Literal["cash", "khqr", "merchant_link"]
    renter_email: str | None = Field(default=None, max_length=254)


class Availability(Range):
    bike_ids: list[str] = Field(max_length=100)


class Maintenance(Range):
    bike_id: str
    tenant_id: str
    reason: str
    key: str
    actor_id: str


class Inspection(BaseModel):
    registration: str = Field(min_length=1, max_length=40)
    fuel_percent: int = Field(ge=0, le=100)
    odometer_km: int = Field(ge=0, le=2_000_000)
    accessories: str = Field(max_length=500)
    condition: str = Field(min_length=1, max_length=2000)
    photos: list[str] = Field(default_factory=list, max_length=8)

    @model_validator(mode="after")
    def distinct(self):
        if len(self.photos) != len(set(self.photos)):
            raise ValueError("Photos must be distinct")
        return self


class Acknowledgment(BaseModel):
    value: Literal["accepted", "disputed"]


class Resolution(BaseModel):
    note: str = Field(min_length=3, max_length=2000)


class Confirmation(BaseModel):
    reference: str = Field(min_length=1, max_length=100)
    amount_minor: int = Field(gt=0)
    currency: Literal["USD", "KHR"]
