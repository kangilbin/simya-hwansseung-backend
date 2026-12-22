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
    first_min: int | None = None   # 이 정류소의 첫차 시각(자정 기준 분, 0~1439). 모르면 None
    last_min: int | None = None    # 이 정류소의 막차 시각(분). 자정을 넘기면 first 보다 작을 수 있다
    departs: tuple[int, ...] = ()  # 이 정류소 출발 시각들(분, 오름차순, 새벽은 +1440). 열차 시간표가 있는 지하철만(평일)
    departs_we: tuple[int, ...] = ()  # 주말·공휴일 출발 시각들(같은 형식)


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

    def is_running(self, at: datetime) -> bool:
        if not self.schedule_reliable:
            return False
        m = at.hour * 60 + at.minute
        s, e = self.service_start_min, self.service_end_min
        if s <= e:
            return s <= m < e
        return m >= s or m < e  # 자정을 넘기는 구간: [start, 24h) ∪ [0, end)
