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
    walk_m: int
    board_lat: float = 0.0   # 지도용: 승차·하차 위치와 그 사이 정류장 좌표(순서대로)
    board_lng: float = 0.0
    alight_lat: float = 0.0
    alight_lng: float = 0.0
    path: list[tuple[float, float]] = []   # (lat, lng) 승차~하차 정류장
    stop_list: list[StopPoint] = []        # 승차~하차 정류장(이름·좌표, 순서대로). 안내 화면의 경유 목록용
    alt_routes: list[str] = []             # 같은 승차·하차 정류장을 지나는 다른 운행 중 버스 번호
    board_stop_id: str = ""               # 승차 정류소·노선 ID(앱이 실시간 도착을 다시 받을 때 쓴다)
    route_id: str = ""
    alight_stop_id: str = ""             # 지하철 실시간 도착을 다시 받을 때 필요(하차역까지 가는 열차만 고른다)
    # 도착 예정·시간표(승차 정류소 기준). 지하철은 열차 시간표로, 버스는 평균 배차 간격으로 안내한다.
    schedule_kind: Literal["timetable", "interval"] = "interval"
    day_type: Literal["weekday", "weekend"] = "weekday"   # 어느 요일 시간표로 계산했나(주말·공휴일이면 weekend)
    reach_min: int = 0                     # 지금부터 이 승차 정류소에 닿기까지(걷기·앞 구간 포함) 분
    eta_min: int | None = None             # 지금부터 이 정류소에 다음 열차가 오기까지 분(시간표가 있을 때만)
    eta_sec: int | None = None             # 같은 값을 초 단위로(카운트다운용)
    next_times: list[str] = []             # 닿은 뒤 탈 수 있는 다음 열차 시각 "HH:MM" (최대 4개)
    first_time: str = ""                   # 이 정류소 첫차·막차 "HH:MM"
    last_time: str = ""
    interval_min: int = 0                  # 평균 배차 간격(분)
    # 서울·경기 버스 실시간 도착(지금 기준). 못 받으면 모두 비어 있고 배차 간격으로 안내한다.
    live: bool = False
    live_sec1: int | None = None           # 첫 버스가 오기까지 초(앱이 이 값부터 1초씩 줄여 보여준다)
    live_sec2: int | None = None
    live_note: str = ""                    # live_sec1 이 없을 때의 안내(운행종료·출발대기 등)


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
