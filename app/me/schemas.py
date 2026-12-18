from datetime import datetime

from pydantic import BaseModel, Field


class TokenOut(BaseModel):
    token: str


class FavoriteIn(BaseModel):
    kind: str = Field(pattern="^(home|work|place)$")
    name: str = Field(min_length=1, max_length=80)
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


class FavoriteOut(FavoriteIn):
    id: int


class HistoryOut(BaseModel):
    id: int
    origin_name: str
    origin_lat: float
    origin_lng: float
    dest_name: str
    dest_lat: float
    dest_lng: float
    created_at: datetime


class FareReportIn(BaseModel):
    origin_lat: float = Field(ge=-90, le=90)
    origin_lng: float = Field(ge=-180, le=180)
    dest_lat: float = Field(ge=-90, le=90)
    dest_lng: float = Field(ge=-180, le=180)
    estimated_fare: int = Field(ge=0, le=500_000)
    actual_fare: int = Field(ge=3_000, le=300_000)
    taken_at: datetime | None = None
