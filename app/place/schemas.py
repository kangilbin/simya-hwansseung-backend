from pydantic import BaseModel


class PlaceHit(BaseModel):
    name: str
    address: str = ""
    lat: float
    lng: float
    source: str  # landmark | stop | naver | address | osm
