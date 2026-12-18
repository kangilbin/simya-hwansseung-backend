from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class Stop:
    id: str
    name: str
    lat: float
    lng: float
    direction: str = ""      # 방면(진행 종점 이름)
    is_turn: bool = False    # 회차 지점 여부
    hub: bool | None = None  # 사람이 지정한 택시 거점 여부(None=자동 판단)
    hub_note: str = ""
    auto_hub: bool | None = None   # 스크립트가 자동 판별한 거점 여부
    auto_note: str = ""


@dataclass(frozen=True)
class BusRoute:
    id: str
    name: str          # 예: N37
    fare: int          # 원
    stops: tuple[Stop, ...]   # 운행 방향 순서
    avg_stop_minutes: float = 2.2
    interval_min: int = 30
    service_start_min: int = 23 * 60 + 30   # 운행 시작(분, 자정 기준)
    service_end_min: int = 5 * 60           # 운행 종료(익일)

    def is_running(self, at: datetime) -> bool:
        m = at.hour * 60 + at.minute
        s, e = self.service_start_min, self.service_end_min
        if s <= e:
            return s <= m < e
        return m >= s or m < e  # 자정을 넘기는 구간: [start, 24h) ∪ [0, end)
