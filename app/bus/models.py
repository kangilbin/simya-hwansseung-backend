from dataclasses import dataclass
from datetime import datetime
from functools import cached_property
from itertools import accumulate

from app.core.geo import haversine_m

MAX_M_PER_MIN = 1000  # 직선거리 기준 승차 속도 상한(시속 60km)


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
    first_min: int | None = None   # 이 정류소의 첫차 시각(자정 기준 분, 0~1439). 모르면 None
    last_min: int | None = None    # 이 정류소의 막차 시각(분). 자정을 넘기면 first 보다 작을 수 있다
    departs: tuple[int, ...] = ()  # 이 정류소 출발 시각들(분, 오름차순, 새벽은 +1440). 열차 시간표가 있는 지하철만(평일)
    departs_we: tuple[int, ...] = ()  # 주말·공휴일 출발 시각들(같은 형식)
    day_windows: tuple[tuple[str, int, int], ...] = ()  # 요일별 (sat|sun|hol, 첫차, 막차). 경기 버스만

    def day_window(self, day: str) -> tuple[int, int] | None:
        """토·일·공휴일 전용 첫차·막차. 없으면 None(평일 값을 쓴다). 공휴일 값이 없으면 일요일 값을 쓴다."""
        for key in (("hol", "sun") if day == "hol" else (day,)):
            for name, first, last in self.day_windows:
                if name == key:
                    return first, last
        return None


def catchable(first: int, last: int, minute: int, wait: int) -> bool:
    """minute 에 정류장에 닿아 탈 수 있는가. 첫차 전이어도 wait 분(소요 시간에 이미 더한 배차 대기) 안에 첫차가 오면 탄다."""
    return in_window(first, last, minute % 1440) or (first - minute) % 1440 <= wait


def in_window(first: int, last: int, minute: int) -> bool:
    """[first, last] 시간창에 minute 이 들어가는가. 자정을 넘기는 창(예: 23:40~04:10)도 처리한다."""
    if first <= last:
        return first <= minute <= last
    return minute >= first or minute <= last


def service_window(times: list[tuple[int, int]]) -> tuple[int, int] | None:
    """정류소별 (첫차, 막차) 목록에서 노선 전체의 운행 시작·종료(분)를 구한다. 가장 이른 첫차~가장 늦은 막차."""
    if not times:
        return None
    # 시각은 원형(24시간)이라, 모든 정류소의 [첫차, 막차]를 덮는 가장 짧은 구간의 시작점을 고른다.
    # (심야 노선은 첫차도 자정을 넘기는 정류소가 있어 단순 최솟값을 쓰면 시작이 00:00 으로 잘못 나온다)
    best: tuple[int, int] | None = None
    for s in {f for f, _ in times}:
        length = 0
        for f, l in times:
            fr = (f - s) % 1440
            lr = (l - s) % 1440
            if lr < fr:
                lr += 1440
            length = max(length, lr)
        if best is None or length < best[1]:
            best = (s, length)
    return best[0], (best[0] + best[1]) % 1440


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
    kind: str = "night"                      # night(심야) / regular(일반)
    route_type: str = ""

    @property
    def schedule_reliable(self) -> bool:
        """운행 시간대가 1시간 미만이면 원본 데이터 오류로 본다.
        (예: 경기 노선 N999고양은 서울시 API가 첫차 23:10·막차 23:30, 배차 0분으로 줌)
        이런 노선은 잘못된 시간에 추천하느니 추천에서 뺀다."""
        return (self.service_end_min - self.service_start_min) % (24 * 60) >= 60

    @cached_property
    def _along_m(self) -> tuple[float, ...]:
        """첫 정류장부터 각 정류장까지 정류장 사이 직선거리의 누적(m)."""
        legs = (haversine_m(a.lat, a.lng, b.lat, b.lng) for a, b in zip(self.stops, self.stops[1:]))
        return tuple(accumulate(legs, initial=0.0))

    def ride_minutes(self, i: int, j: int) -> int:
        """i 정류장에서 j 정류장까지 승차 시간. 정류장 수 × 평균이 기본이고, 정류장 간격이 긴
        고속도로 구간이 몇 분으로 나오지 않게 직선거리를 시속 60km 로 간 시간보다 짧게 잡지 않는다."""
        by_distance = (self._along_m[j] - self._along_m[i]) / MAX_M_PER_MIN
        return round(max((j - i) * self.avg_stop_minutes, by_distance))

    @property
    def is_airport(self) -> bool:
        """공항버스(서울 routeType 1, 경기 '…공항버스'). 원본의 요금이 실제보다 훨씬 싸게 들어 있고
        중간에 갈아타는 용도로 탈 수 없어 추천에서 뺀다. 공항철도는 해당하지 않는다."""
        return self.route_type == "1" or "공항버스" in self.route_type

    def is_running(self, at: datetime) -> bool:
        if self.is_airport:
            return False
        # 열차 시간표가 있는 지하철은 운행 시간대로 거르지 않는다. 하루 몇 대뿐인 패턴(막차의 '○○행')이 오류로 걸러지면 안 되고,
        # 탈 수 있는지는 다음 열차 시각으로 판단한다(search_night_route._wait_min).
        if self.kind == "subway" and any(st.departs for st in self.stops):
            return True
        if not self.schedule_reliable:
            return False
        m = at.hour * 60 + at.minute
        s, e = self.service_start_min, self.service_end_min
        if s <= e:
            return s <= m < e
        return m >= s or m < e  # 자정을 넘기는 구간: [start, 24h) ∪ [0, end)
