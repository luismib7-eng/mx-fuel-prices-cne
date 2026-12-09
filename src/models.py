"""Pydantic v2 models: Actor input and flat output item."""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class FuelType(str, Enum):
    ALL = "all"
    REGULAR = "regular"
    PREMIUM = "premium"
    DIESEL = "diesel"


class SortBy(str, Enum):
    PRICE_ASC = "price_asc"
    DISTANCE_ASC = "distance_asc"


class ActorInput(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    radius_km: float = Field(default=5.0, alias="radiusKm", gt=0, le=500)
    postal_code: str | None = Field(default=None, alias="postalCode")
    state: str | None = None
    fuel_type: FuelType = Field(default=FuelType.ALL, alias="fuelType")
    sort_by: SortBy = Field(default=SortBy.PRICE_ASC, alias="sortBy")
    max_results: int = Field(default=25, alias="maxResults", ge=1, le=20000)
    force_refresh: bool = Field(default=False, alias="forceRefresh")

    @field_validator("postal_code", "state", mode="before")
    @classmethod
    def _blank_to_none(cls, v: object) -> object:
        if isinstance(v, str) and not v.strip():
            return None
        return v.strip() if isinstance(v, str) else v

    @field_validator("postal_code")
    @classmethod
    def _cp_digits(cls, v: str | None) -> str | None:
        if v is None:
            return v
        digits = "".join(ch for ch in v if ch.isdigit())
        if len(digits) != 5:
            raise ValueError("postalCode must be a 5-digit Mexican código postal, e.g. '45116'")
        return digits

    @model_validator(mode="after")
    def _coords_pair(self) -> "ActorInput":
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("Send both 'latitude' and 'longitude', or neither.")
        return self

    @property
    def has_coords(self) -> bool:
        return self.latitude is not None and self.longitude is not None


class StationPrice(BaseModel):
    """One gas station (estación de servicio) with its current CNE-reported prices. Flat, MCP-friendly."""

    place_id: str
    cre_permit: str | None
    station_name: str
    brand: str | None
    latitude: float | None
    longitude: float | None
    distance_km: float | None
    price_regular: float | None
    price_premium: float | None
    price_diesel: float | None
    currency: str = "MXN"
    updated_at: str
    source_url: str
