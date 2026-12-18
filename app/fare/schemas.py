from datetime import datetime

from pydantic import BaseModel, Field


class FareReportIn(BaseModel):
    origin_lat: float = Field(ge=-90, le=90)
    origin_lng: float = Field(ge=-180, le=180)
    dest_lat: float = Field(ge=-90, le=90)
    dest_lng: float = Field(ge=-180, le=180)
    estimated_fare: int = Field(ge=0, le=500_000)
    actual_fare: int = Field(ge=3_000, le=300_000)
    taken_at: datetime | None = None
