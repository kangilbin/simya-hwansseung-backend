from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class Place(BaseModel):
    name: str = ""
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


class SearchRequest(BaseModel):
    origin: Place
    destination: Place
    depart_at: datetime | None = None  # 없으면 서버 현재 시각(KST)
    sort: Literal["recommended", "cheapest", "fastest"] = "recommended"  # 추천 / 최소비용 / 최단시간


class BusLeg(BaseModel):
    route_name: str
    board: str
    alight: str
    direction: str = ""  # 방면
    alight_note: str = ""  # 하차 지점이 택시 잡기 쉬운 이유
    also_routes: list[str] = []  # 같은 정류장에 서는 다른 N버스(중복 옵션을 합친 것)
    stops: int
    minutes: int
    fare: int
    wait_minutes: int
    walk_m: int
    board_lat: float = 0.0   # 지도용: 승차·하차 위치와 그 사이 정류장 좌표(순서대로)
    board_lng: float = 0.0
    alight_lat: float = 0.0
    alight_lng: float = 0.0
    path: list[tuple[float, float]] = []   # (lat, lng) 승차~하차 정류장


class TaxiLeg(BaseModel):
    from_name: str
    from_lat: float
    from_lng: float
    distance_m: int
    minutes: int
    fare: int
    deeplink: str
    walk: bool = False  # true 면 택시 없이 도보(목적지 바로 앞에서 내림). fare 0


class RouteOption(BaseModel):
    kind: str  # "taxi" | "bus_taxi"
    total_fare: int
    total_minutes: int
    saved: int  # 택시 단독 대비 절감액(택시 단독은 0)
    bus: BusLeg | None = None
    taxi: TaxiLeg


class SearchResponse(BaseModel):
    options: list[RouteOption]
    night_surcharge: float
    bus_in_service: bool = True  # 심야버스 운행 시간대 여부
