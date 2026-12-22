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


class StopPoint(BaseModel):
    name: str
    lat: float
    lng: float


class BusLeg(BaseModel):
    route_name: str
    mode: Literal["bus", "subway"] = "bus"  # 화면에서 '버스'/'지하철'을 구분해 보여주기 위함
    board: str
    alight: str
    direction: str = ""  # 방면
    alight_note: str = ""  # 하차 지점이 택시 잡기 쉬운 이유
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
    stop_list: list[StopPoint] = []        # 승차~하차 정류장(이름·좌표, 순서대로). 안내 화면의 경유 목록용
    alt_routes: list[str] = []             # 같은 승차·하차 정류장을 지나는 다른 운행 중 버스 번호


class TaxiLeg(BaseModel):
    from_name: str
    from_lat: float
    from_lng: float
    distance_m: int
    minutes: int
    fare: int
    deeplink: str
    walk: bool = False  # true 면 택시 없이 도보(목적지 바로 앞에서 내림). fare 0
    exact: bool = False  # true 면 거리·경로를 실제 도로(길찾기)로 구한 값, false 면 직선 기반 추정
    path: list[tuple[float, float]] = []   # (lat, lng) 택시 구간 실제 도로 경로(없으면 지도에서 직선)


class RouteOption(BaseModel):
    kind: str  # "taxi" | "bus_taxi"
    tags: list[Literal["cheapest", "fastest"]] = []  # 이 옵션이 어떤 기준에서 1등인가
    total_fare: int
    total_minutes: int
    saved: int  # 택시 단독 대비 절감액(택시 단독은 0)
    bus: BusLeg | None = None
    bus2: BusLeg | None = None   # 환승해서 타는 두 번째 대중교통(없으면 환승 없음). walk_m 은 환승 도보 거리
    taxi: TaxiLeg


class SearchResponse(BaseModel):
    options: list[RouteOption]
    night_surcharge: float
    bus_in_service: bool = True  # 심야버스 운행 시간대 여부
