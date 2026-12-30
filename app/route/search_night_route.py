"""핵심 유스케이스: 대중교통으로 목적지 가까이 간 뒤 남은 구간만 택시로 가는 경로 탐색.

돈이 부족한 사용자가 택시비를 줄이는 것이 목적이라 결과는 두 가지만 낸다: 최소비용 / 최단시간.
1) 노선마다 '이 노선에서 가장 싼 하차 지점'과 '가장 빠른 하차 지점'을 직선 기반 추정으로 고른다(외부 호출 없음).
2) 노선들 중 최소비용·최단시간 하나씩만 뽑는다(+택시만 타는 경우).
3) 그 몇 개의 택시 구간만 길찾기로 실제 도로 거리를 받아 요금을 바로잡고, 그 값으로 1등을 다시 정한다.
"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta
from statistics import median
from urllib.parse import quote
from zoneinfo import ZoneInfo

import holidays

from app.bus.arrival import arrival_at, cached_window, stop_window
from app.bus.subway_arrival import subway_arrival
from app.bus.hubs import NO_STOP, alight_note, build_index
from app.bus.models import BusRoute, catchable
from app.bus.provider import BusProvider
from app.core import config
from app.core.geo import haversine_m, road_distance_m
from app.core.region import in_seoul
from app.taxi.directions import Directions
from app.taxi.fare import STEP_M, estimate_fare, estimate_minutes, night_multiplier

from .schemas import BusLeg, Place, RouteOption, SearchResponse, StopPoint, TaxiLeg

MAX_WALK_M = 800        # 승차 정류장까지 허용 도보
WALK_M_PER_MIN = 70
MAX_RIDE_MIN = 100      # 버스 탑승 상한
MAX_RIDE_STOPS = 80
WALK_ONLY_M = 1000      # 목적지까지(출발지 또는 내린 곳에서) 이 거리 안이면 택시 없이 걸어간다(기본값)
TRANSFER_M = 300        # 환승: 내린 곳에서 이 직선거리 안의 다른 노선 정류장으로 갈아탈 수 있다(지하철↔지하철·버스 모두)
TRANSFER_BASE_MIN = 3   # 환승 이동에 더하는 고정 시간(승강장·출입구 이동). 실제 역 구조는 몰라서 추정값
TRANSFER_DETOUR = 1.3   # 환승 도보의 직선 → 도로 보정
FARE_TIE_WON = 300      # 최소비용을 고를 때 이 금액 이내 차이는 같은 값으로 보고 더 빠른 쪽을 고른다(50원 아끼려고 40분 더 걸리는 경로를 1등으로 올리지 않는다)
TRADE_WON = 2000        # 최소비용이라도 이 금액까지 더 내고
TRADE_MIN = 30          # 이 분 이상 빨라지면 그쪽을 고른다(1,300원 아끼려고 2시간 반 더 걸리는 경로를 1등으로 올리지 않는다)
NEAR_DEST_M = 3000      # 환승해서 탈 노선은 목적지 이 거리 안에 정류장이 하나라도 있어야 한다
KST = ZoneInfo("Asia/Seoul")


def _taxi_leg(
    name: str, a_lat: float, a_lng: float, dest: Place, at: datetime,
    allow_walk: bool = False, directions: Directions | None = None,
) -> TaxiLeg:
    """a → 목적지 택시 구간. directions 가 있고 응답이 오면 실제 도로 거리·경로, 아니면 직선 기반 추정."""
    est = road_distance_m(a_lat, a_lng, dest.lat, dest.lng)
    if allow_walk and est <= WALK_ONLY_M:
        return TaxiLeg(from_name=name, from_lat=a_lat, from_lng=a_lng, distance_m=int(est),
                       minutes=max(1, round(est / WALK_M_PER_MIN)), fare=0, deeplink="", walk=True)
    road = directions.road(a_lat, a_lng, dest.lat, dest.lng) if directions else None
    d = road.distance_m if road else est
    api_fare = road.taxi_fare if road else None
    cross_city = in_seoul(a_lat, a_lng) != in_seoul(dest.lat, dest.lng)
    link = f"kakaot://launch?type=taxi&origin={a_lat},{a_lng}&dest={dest.lat},{dest.lng}"
    return TaxiLeg(
        from_name=name, from_lat=a_lat, from_lng=a_lng,
        distance_m=int(d), minutes=estimate_minutes(d), fare=estimate_fare(d, at, cross_city, api_fare),
        deeplink=link + f"&dest_name={quote(dest.name)}",
        exact=road is not None, path=[list(p) for p in road.path] if road else [],
    )


_hub_cache: dict[int, dict[str, str]] = {}


def clear_hub_cache() -> None:
    _hub_cache.clear()
    _grid_cache.clear()


def _hubs(provider: BusProvider) -> dict[str, str]:
    key = id(provider)
    if key not in _hub_cache:
        _hub_cache[key] = build_index(provider.night_routes())
    return _hub_cache[key]


class _CandMixin:
    """직행(Cand)과 환승(TCand) 후보가 같이 쓰는 시간·요금 계산. 하위 클래스는 walk_m/taxi_m/fare/alight_stop/transit_min 을 준다."""

    @property
    def walk_min(self) -> int:
        return round(self.walk_m / WALK_M_PER_MIN)

    def est_minutes(self) -> int:
        return self.transit_min + _last_leg_min(self.taxi_m)

    def est_fare(self, dest: Place, at: datetime) -> int:
        return _est_fare(self.fare, self.alight_stop, self.taxi_m, dest, at)


@dataclass(frozen=True)
class Cand(_CandMixin):
    """한 노선에서 고른 '여기서 타서 여기서 내린다' 후보(추정값 포함)."""
    route: BusRoute
    board_i: int
    alight_i: int
    walk_m: float
    wait_min: int
    ride_min: int
    taxi_m: float          # 내린 곳 → 목적지 추정 도로 거리
    note: str

    @property
    def key(self) -> tuple:
        return (self.route.id, self.board_i, self.alight_i)

    @property
    def fare(self) -> int:
        return self.route.fare

    @property
    def alight_stop(self):
        return self.route.stops[self.alight_i]

    @property
    def transit_min(self) -> int:
        return self.walk_min + self.wait_min + self.ride_min


def _pick_cheapest(items, fare, minutes):
    """최소비용: 가장 싼 요금에서 FARE_TIE_WON 이내인 것들 중 가장 빠른 것.
    단, 그것보다 TRADE_WON 이내로 더 내고 TRADE_MIN 분 이상 빠른 것이 있으면 그중 가장 빠른 것."""
    lo = min(fare(i) for i in items)
    base = min((i for i in items if fare(i) <= lo + FARE_TIE_WON), key=lambda i: (minutes(i), fare(i)))
    faster = [i for i in items if fare(i) <= fare(base) + TRADE_WON and minutes(i) <= minutes(base) - TRADE_MIN]
    return min(faster, key=lambda i: (minutes(i), fare(i))) if faster else base


def _stop_open(stop, minute: int, weekend: bool = False, day: str = "weekday", wait: int = 0) -> bool:
    """minute(자정 기준 분)에 닿아 이 정류소에서 탈 수 있는가(`catchable`). 시간창을 모르면 열려 있다고 본다.
    일요일·공휴일(`weekend`)이고 주말 열차 시간표가 있는 역은 그 시간표의 첫차·막차로 판단한다."""
    first, last = stop.first_min, stop.last_min
    if weekend and stop.departs_we:
        first, last = stop.departs_we[0] % 1440, stop.departs_we[-1] % 1440
    elif window := stop.day_window(day):
        first, last = window
    if first is None or last is None:
        return True
    return catchable(first, last, minute, wait)


MAX_TRAIN_WAIT_MIN = 40   # 다음 열차가 이보다 늦게 오는 운행 패턴은 지금 탈 것으로 치지 않는다


def _wait_min(route: BusRoute, stop, at: datetime, reach_min: int) -> int | None:
    """타는 곳에서 기다리는 분. 열차 시간표가 있으면 닿은 뒤 첫 열차까지(MAX_TRAIN_WAIT_MIN 안에 없으면 None),
    없으면(버스) 평균 배차 간격의 절반."""
    if route.kind != "subway" or not stop.departs:
        return route.interval_min // 2
    catch = at.hour * 60 + at.minute + (1440 if at.hour < 4 else 0) + reach_min
    # 일요일·공휴일은 주말 시간표만 본다(그 막차가 지났는데 평일 열차를 안내하면 놓친다)
    departs = stop.departs_we if is_weekend_service(at) and stop.departs_we else stop.departs
    wait = next((d - catch for d in departs if d >= catch), None)
    return wait if wait is not None and wait <= MAX_TRAIN_WAIT_MIN else None


def _last_leg_min(taxi_m: float) -> int:
    return max(1, round(taxi_m / WALK_M_PER_MIN)) if taxi_m <= WALK_ONLY_M else estimate_minutes(taxi_m)


def _est_fare(transit_fare: int, alight, taxi_m: float, dest: Place, at: datetime) -> int:
    if taxi_m <= WALK_ONLY_M:
        return transit_fare
    return transit_fare + estimate_fare(taxi_m, at, in_seoul(alight.lat, alight.lng) != in_seoul(dest.lat, dest.lng))


@dataclass(frozen=True)
class TCand(_CandMixin):
    """환승 1회 후보: A 노선으로 가다 내려서 걸어 B 노선으로 갈아타고, 내린 곳에서 목적지까지 택시(또는 도보).
    버스·지하철 어느 조합이든 같은 규칙이다."""
    a: BusRoute
    a_board: int
    a_alight: int
    b: BusRoute
    b_board: int
    b_alight: int
    walk_m: float          # 출발지 → A 승차
    wait_a: int
    ride_a: int
    tr_m: float            # A 하차 → B 승차 도보(도로 기준 추정)
    wait_b: int
    ride_b: int
    taxi_m: float
    note: str

    @property
    def tr_min(self) -> int:
        return round(self.tr_m / WALK_M_PER_MIN) + TRANSFER_BASE_MIN

    @property
    def key(self) -> tuple:
        return (self.a.id, self.a_board, self.a_alight, self.b.id, self.b_board, self.b_alight)

    @property
    def fare(self) -> int:
        # 수도권 환승 할인: 갈아탈 때 기본요금을 다시 받지 않는다. 두 요금 중 큰 쪽으로 근사(거리 추가요금은 반영 못 함)
        return max(self.a.fare, self.b.fare)

    @property
    def alight_stop(self):
        return self.b.stops[self.b_alight]

    @property
    def transit_min(self) -> int:
        return self.walk_min + self.wait_a + self.ride_a + self.tr_min + self.wait_b + self.ride_b


# ---- 환승 탐색 ---------------------------------------------------------------------------------
_CELL_LAT, _CELL_LNG = 0.003, 0.0038   # 격자 한 칸 약 330m
_grid_cache: dict[int, tuple[list[BusRoute], dict[tuple[int, int], list[tuple[int, int]]]]] = {}


def _cell(lat: float, lng: float) -> tuple[int, int]:
    return int(lat // _CELL_LAT), int(lng // _CELL_LNG)


def _grid(routes: list[BusRoute]) -> dict[tuple[int, int], list[tuple[int, int]]]:
    """좌표 격자 → [(노선 번호, 정류장 번호)]. 노선 목록이 바뀌지 않는 동안 한 번만 만든다."""
    hit = _grid_cache.get(id(routes))
    if hit and hit[0] is routes:
        return hit[1]
    g: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for ri, r in enumerate(routes):
        for si, st in enumerate(r.stops):
            g.setdefault(_cell(st.lat, st.lng), []).append((ri, si))
    _grid_cache.clear()   # 격자는 현재 노선 목록 것 하나만 둔다(옛 목록 전체가 메모리에 남지 않게)
    _grid_cache[id(routes)] = (routes, g)
    return g


def _near(routes: list[BusRoute], grid, lat: float, lng: float, radius_m: float):
    """(lat, lng) 에서 radius_m 직선거리 안의 정류장 (노선 번호, 정류장 번호, 거리)."""
    ci, cj = _cell(lat, lng)
    max_dlat, max_dlng = radius_m / 110_000, radius_m / 80_000   # 이보다 벌어지면 반경 밖(거리 계산 생략용, 수도권 위도 기준 여유값)
    di = int(radius_m / 111_000 / _CELL_LAT) + 1
    dj = int(radius_m / 88_000 / _CELL_LNG) + 1
    for i in range(ci - di, ci + di + 1):
        for j in range(cj - dj, cj + dj + 1):
            for ri, si in grid.get((i, j), ()):
                st = routes[ri].stops[si]
                if abs(st.lat - lat) > max_dlat or abs(st.lng - lng) > max_dlng:
                    continue
                d = haversine_m(lat, lng, st.lat, st.lng)
                if d <= radius_m:
                    yield ri, si, d


def _transfer_cands(
    routes: list[BusRoute], origin: Place, dest: Place, at: datetime, direct_m: float, hubs: dict[str, str],
    closed: frozenset = frozenset(),
) -> list[TCand]:
    """환승 1회 후보 중 (최소비용, 최단시간) 하나씩. 없으면 빈 목록."""
    grid = _grid(routes)
    now_min = at.hour * 60 + at.minute
    weekend, day = is_weekend_service(at), service_day(at)
    near_dest = {ri for ri, _, _ in _near(routes, grid, dest.lat, dest.lng, NEAR_DEST_M)}
    if not near_dest:
        return []
    b_grid = {cell: kept for cell, items in grid.items() if (kept := [x for x in items if x[0] in near_dest])}

    # A 노선마다, 출발지에서 가장 가깝고 지금 탈 수 있는 승차 정류장 하나
    boards: dict[int, tuple[int, float]] = {}
    for ri, si, w in _near(routes, grid, origin.lat, origin.lng, MAX_WALK_M):
        r, st = routes[ri], routes[ri].stops[si]
        if NO_STOP.search(st.name) or not r.is_running(at) or (r.id, st.id) in closed:
            continue
        if not st.departs and not _stop_open(st, now_min + round(w / WALK_M_PER_MIN), weekend, day, r.interval_min // 2):
            continue
        if ri not in boards or w < boards[ri][1]:
            boards[ri] = (si, w)

    memo: dict[tuple[int, int], tuple] = {}

    def alights(rj: int, yj: int) -> tuple:
        """B 노선을 yj 에서 타서 내릴 곳 중 (가장 싼, 가장 빠른): (정류장 번호, 승차 분, 목적지까지 거리, 안내문)"""
        if (rj, yj) in memo:
            return memo[(rj, yj)]
        b = routes[rj]
        cheap = fast = None
        for zj in range(yj + 1, min(len(b.stops), yj + 1 + MAX_RIDE_STOPS)):
            ride = b.ride_minutes(yj, zj)
            if ride > MAX_RIDE_MIN:
                break
            z = b.stops[zj]
            note = alight_note(z, hubs)
            if note is None:
                if z.is_turn:
                    break
                continue
            d = road_distance_m(z.lat, z.lng, dest.lat, dest.lng)
            if d < direct_m:
                item = (zj, ride, d, note)
                kc, kf = (round(d / STEP_M), ride), (ride + _last_leg_min(d), round(d / STEP_M))
                if cheap is None or kc < cheap[0]:
                    cheap = (kc, item)
                if fast is None or kf < fast[0]:
                    fast = (kf, item)
            if z.is_turn:
                break
        memo[(rj, yj)] = (cheap[1] if cheap else None, fast[1] if fast else None)
        return memo[(rj, yj)]

    found: list[TCand] = []
    for ai, (bi, walk_m) in boards.items():
        a = routes[ai]
        walk_min = round(walk_m / WALK_M_PER_MIN)
        wait_a = _wait_min(a, a.stops[bi], at, walk_min)
        if wait_a is None:
            continue
        for xi in range(bi + 1, min(len(a.stops), bi + 1 + MAX_RIDE_STOPS)):
            ride_a = a.ride_minutes(bi, xi)
            if ride_a > MAX_RIDE_MIN:
                break
            sx = a.stops[xi]
            if not NO_STOP.search(sx.name):
                for rj, yj, dist in _near(routes, b_grid, sx.lat, sx.lng, TRANSFER_M):
                    if rj == ai:
                        continue
                    b = routes[rj]
                    sy = b.stops[yj]
                    if yj >= len(b.stops) - 1 or NO_STOP.search(sy.name) or not b.is_running(at):
                        continue
                    tr_m = dist * TRANSFER_DETOUR
                    arrive = now_min + walk_min + wait_a + ride_a + round(tr_m / WALK_M_PER_MIN) + TRANSFER_BASE_MIN
                    if (b.id, sy.id) in closed or (not sy.departs and not _stop_open(sy, arrive, weekend, day, b.interval_min // 2)):
                        continue  # 갈아탈 시각에 B 노선 막차가 지났다
                    wait_b = _wait_min(b, sy, at, arrive - now_min)
                    if wait_b is None:
                        continue
                    for pick in set(alights(rj, yj)) - {None}:
                        zj, ride_b, d, note = pick
                        found.append(TCand(a, bi, xi, b, yj, zj, walk_m, wait_a, ride_a, tr_m, wait_b, ride_b, d, note))
            if sx.is_turn:
                break
    if not found:
        return []
    fare = {id(c): c.est_fare(dest, at) for c in found}
    cheap = _pick_cheapest(found, lambda c: fare[id(c)], lambda c: c.est_minutes())
    fast = min(found, key=lambda c: (c.est_minutes(), fare[id(c)]))
    return [cheap] if fast is cheap else [cheap, fast]


def _boards(routes: list[BusRoute], origin: Place) -> list[tuple[BusRoute, list[tuple[int, float]]]]:
    """출발지에서 걸어갈 수 있는 정류장이 있는 노선과 그 (정류장 번호, 도보 거리). 노선·정류장 순서는 원래 목록 그대로."""
    found: dict[int, list[tuple[int, float]]] = {}
    for ri, si, w in _near(routes, _grid(routes), origin.lat, origin.lng, MAX_WALK_M):
        found.setdefault(ri, []).append((si, w))
    return [(routes[ri], sorted(found[ri])) for ri in sorted(found)]


def _route_candidates(
    route: BusRoute, near: list[tuple[int, float]], dest: Place, at: datetime, direct_m: float, hubs: dict[str, str],
    closed: frozenset = frozenset(),
) -> tuple[Cand, Cand] | None:
    """이 노선의 (가장 싼 후보, 가장 빠른 후보). 탈 수 없으면 None."""
    stops = route.stops
    boards = [(i, w) for i, w in near if not NO_STOP.search(stops[i].name)]  # 이 버스가 서지 않는 정류장에서는 탈 수 없다
    if not boards:
        return None
    cheapest: tuple[tuple, Cand] | None = None
    fastest: tuple[tuple, Cand] | None = None
    for board_i, walk in boards:
        walk_min = round(walk / WALK_M_PER_MIN)
        if (route.id, stops[board_i].id) in closed:
            continue
        wait = _wait_min(route, stops[board_i], at, walk_min)
        if wait is None:
            continue  # 곧 오는 열차가 없는 운행 패턴
        if not stops[board_i].departs and not _stop_open(stops[board_i], at.hour * 60 + at.minute + walk_min, is_weekend_service(at), service_day(at), wait):
            continue  # 걸어서 닿는 시각에 이미 막차가 지났거나 첫차 전이면 탈 수 없다
        for j in range(board_i + 1, min(len(stops), board_i + 1 + MAX_RIDE_STOPS)):
            ride_min = route.ride_minutes(board_i, j)
            if ride_min > MAX_RIDE_MIN:
                break
            s = stops[j]
            note = alight_note(s, hubs)
            if note is None:
                if s.is_turn:
                    break
                continue  # 차고지·단지 앞 등 내리면 안 되는 곳
            d = road_distance_m(s.lat, s.lng, dest.lat, dest.lng)
            if d < direct_m:  # 출발지보다 목적지에 가까워지는 곳만(안 가까워지면 버스를 탈 이유가 없다)
                c = Cand(route, board_i, j, walk, wait, ride_min, d, note)
                k_cheap = (round(d / STEP_M), c.est_minutes())
                k_fast = (c.est_minutes(), round(d / STEP_M))
                if cheapest is None or k_cheap < cheapest[0]:
                    cheapest = (k_cheap, c)
                if fastest is None or k_fast < fastest[0]:
                    fastest = (k_fast, c)
            if s.is_turn:
                break  # 회차 지점을 지나서는 내리지 않는다
    return (cheapest[1], fastest[1]) if cheapest and fastest else None


def _alt_routes(route: BusRoute, board_i: int, alight_i: int, routes: list[BusRoute], at: datetime) -> list[str]:
    """같은 승차·하차 정류장을 같은 방향으로 지나는 다른 운행 중 노선 번호(최대 5개)."""
    b, a = route.stops[board_i].id, route.stops[alight_i].id
    out: list[str] = []
    for r in routes:
        if r.id == route.id or r.name == route.name or r.name in out or not r.is_running(at):  # 같은 이름은 지하철의 다른 운행 패턴
            continue
        ids = [s.id for s in r.stops]
        if b in ids and a in ids and ids.index(b) < ids.index(a) and _wait_min(r, r.stops[ids.index(b)], at, 0) is not None:
            out.append(r.name)
            if len(out) == 5:
                break
    return out


_KR_HOLIDAYS = holidays.country_holidays("KR")


def service_day(at: datetime) -> str:
    """버스 요일 시간표 구분: weekday | sat | sun | hol. 새벽 0~4시는 전날 운행의 연장으로 본다."""
    d = (at - timedelta(days=1) if at.hour < 4 else at).date()
    if d in _KR_HOLIDAYS:
        return "hol"
    return {5: "sat", 6: "sun"}.get(d.weekday(), "weekday")


def is_weekend_service(at: datetime) -> bool:
    """일요일·공휴일 시간표를 쓰는 날인가. 새벽 0~4시 열차는 전날 운행의 연장이라 전날 기준으로 판단한다.
    받은 `주말` 시간표는 막차가 평일보다 50~60분 빠른 일요일·공휴일 모양이라, 토요일은 평일 시간표로 본다(토요일 밤은 평일과 비슷하다고 보는 추정)."""
    d = (at - timedelta(days=1) if at.hour < 4 else at).date()
    return d.weekday() == 6 or d in _KR_HOLIDAYS


def _hhmm(minute: int) -> str:
    m = minute % 1440
    return f"{m // 60:02d}:{m % 60:02d}"


NEXT_TRAINS = 4   # 시간표에 보여줄 다음 열차 수


HEADWAY_WINDOW_MIN = 30   # 배차 간격은 타는 시각 앞뒤 이만큼의 열차로 센다(하루 한 값이면 낮에도 밤 간격이 나온다)


def _headway(route: BusRoute, board_i: int, alight_i: int, routes: list[BusRoute], day: str, catch: int) -> int | None:
    """지하철 배차 간격(분). 타는 역에서 내리는 역까지 가는 같은 호선의 열차를 행선지와 상관없이 모아 센다.
    순환선을 반대로 돌아 닿는 열차는 정류장 수가 훨씬 많아 빠진다. 열차가 2대 미만이면 None."""
    board, alight, span = route.stops[board_i].id, route.stops[alight_i].id, alight_i - board_i
    times: set[int] = set()
    for r in routes:
        if r.kind != "subway" or r.route_type != route.route_type:
            continue
        ids = [s.id for s in r.stops]
        if board not in ids or alight not in ids[ids.index(board) + 1 : ids.index(board) + span + 3]:
            continue
        stop = r.stops[ids.index(board)]
        departs = (stop.departs_we or stop.departs) if day == "weekend" else stop.departs
        times.update(d for d in departs if abs(d - catch) <= HEADWAY_WINDOW_MIN)
    gaps = [b - a for a, b in zip(sorted(times), sorted(times)[1:])]
    return max(1, round(median(gaps))) if gaps else None


def _schedule(route: BusRoute, board_i: int, at: datetime, reach_min: int, after_reach: bool = False) -> dict:
    """승차 정류소의 도착 예정·시간표. 열차 시간표(departs)가 있으면 정확히, 없으면 평균 배차 간격으로 안내한다.
    주말·공휴일엔 주말 시간표를 쓰되, 거기에 탈 수 있는 열차가 남아 있지 않으면(데이터가 자정 전에 끊긴 경우 등) 평일 시간표로 대신한다."""
    stop = route.stops[board_i]
    now = at.hour * 60 + at.minute + (1440 if at.hour < 4 else 0)   # 시간표는 새벽을 +24시간으로 적는다
    now_s = now * 60 + at.second
    # 첫 구간은 '지금 이 역에 오는 열차'를 그대로 보여준다. 환승해서 타는 구간만 그 역에 닿은 뒤의 열차로 센다.
    catch = now + (reach_min if after_reach else 0)
    tables = [("weekend", stop.departs_we), ("weekday", stop.departs)] if is_weekend_service(at) else [("weekday", stop.departs)]
    tables = [(k, d) for k, d in tables if d]
    day, departs = next(((k, d) for k, d in tables if d[-1] >= catch), tables[-1] if tables else ("weekday", ()))
    out: dict = dict(
        schedule_kind="interval", next_times=[], eta_min=None, reach_min=reach_min, interval_min=route.interval_min,
        first_time=_hhmm(departs[0]) if day == "weekend" else (_hhmm(stop.first_min) if stop.first_min is not None else ""),
        last_time=_hhmm(departs[-1]) if day == "weekend" else (_hhmm(stop.last_min) if stop.last_min is not None else ""),
        day_type=day,
    )
    if window := stop.day_window(service_day(at)):  # 토·일·공휴일 전용 첫차·막차가 있는 버스
        out.update(first_time=_hhmm(window[0]), last_time=_hhmm(window[1]), day_type="weekend")
    if not departs:
        return out
    upcoming = [d for d in departs if d >= catch][:NEXT_TRAINS]
    out.update(schedule_kind="timetable", next_times=[_hhmm(d) for d in upcoming], eta_min=upcoming[0] - now if upcoming else None,
               eta_sec=max(0, upcoming[0] * 60 - now_s) if upcoming else None)
    return out


def _live_wanted(route: BusRoute) -> bool:
    return route.kind != "subway" and not route.id.startswith("S")   # 서울·경기 버스만


def _live_targets(c: Cand | TCand) -> list[tuple[BusRoute, int]]:
    """후보가 타는 버스 구간들의 (노선, 승차 정류장 인덱스)."""
    legs = [(c.a, c.a_board)] if isinstance(c, TCand) else [(c.route, c.board_i)]   # 환승해서 타는 차는 지금 도착으로 안내하지 않는다
    return [(r, i) for r, i in legs if _live_wanted(r)]


LIVE_WINDOW_S = 300   # 출발 시각이 지금과 이 안일 때만 지하철 실시간을 붙인다(하루 한도를 아낀다)


_STARTED = datetime.now(KST)


def _now() -> datetime:
    """검색 기준 시각. 테스트 설정(config.FAKE_NOW)이 있으면 그 시각부터 흐른다."""
    real = datetime.now(KST)
    if not config.FAKE_NOW:
        return real
    return datetime.fromisoformat(config.FAKE_NOW).replace(tzinfo=KST) + (real - _STARTED)


def _live(route: BusRoute, board_i: int, alight_i: int, routes: list[BusRoute], at: datetime) -> dict:
    """서울·경기 버스와 지하철에 실시간 도착을 붙인다. 못 받으면 빈 값(지하철은 시간표로 안내한다)."""
    if config.FAKE_NOW:   # 다른 시각으로 시험 중이면 지금의 실시간 도착은 맞지 않는다
        return {}
    if _live_wanted(route):
        a = arrival_at(route.stops[board_i].id, route.id)
    elif config.SUBWAY_LIVE and route.kind == "subway" and abs((at - datetime.now(KST)).total_seconds()) <= LIVE_WINDOW_S:
        a = subway_arrival(route, board_i, alight_i, routes)
    else:
        return {}
    return {} if a is None else dict(live=True, live_sec1=a.sec1, live_sec2=a.sec2, live_note=a.note)


def _direction(stops, board_i: int) -> str:
    """승차 정류장에서의 방면. 경기 노선은 회차한 뒤에도 방면이 회차점 이름으로 저장돼 있어 종점 이름으로 바꾼다."""
    turn = next((i for i, s in enumerate(stops) if s.is_turn), None)
    if turn is not None and board_i >= turn and stops[board_i].direction == stops[turn].name:
        return stops[-1].name
    return stops[board_i].direction


def _bus_leg(
    route: BusRoute, board_i: int, alight_i: int, ride_min: int, walk_m: float, note: str,
    routes: list[BusRoute], at: datetime, reach_min: int, after_reach: bool = False,
) -> BusLeg:
    stops = route.stops
    schedule = _schedule(route, board_i, at, reach_min, after_reach)
    if window := cached_window(route.id, stops[board_i].id, at):  # 당일 조회한 서울 버스 첫차·막차
        schedule.update(first_time=_hhmm(window[0]), last_time=_hhmm(window[1]))
    if route.kind == "subway":
        catch = at.hour * 60 + at.minute + (1440 if at.hour < 4 else 0) + (reach_min if after_reach else 0)
        if headway := _headway(route, board_i, alight_i, routes, schedule["day_type"], catch):
            schedule["interval_min"] = headway
    return BusLeg(
        board_stop_id=stops[board_i].id, route_id=route.id, alight_stop_id=stops[alight_i].id,
        **schedule, **({} if after_reach else _live(route, board_i, alight_i, routes, at)),
        route_name=route.name, mode="subway" if route.kind == "subway" else "bus", board=stops[board_i].name, alight=stops[alight_i].name,
        direction=_direction(stops, board_i),
        alight_note=note,
        stops=alight_i - board_i, minutes=ride_min, fare=route.fare,
        walk_m=int(walk_m),
        board_lat=stops[board_i].lat, board_lng=stops[board_i].lng,
        alight_lat=stops[alight_i].lat, alight_lng=stops[alight_i].lng,
        path=[(s.lat, s.lng) for s in stops[board_i : alight_i + 1]],
        stop_list=[StopPoint(name=s.name, lat=s.lat, lng=s.lng) for s in stops[board_i : alight_i + 1]],
        alt_routes=_alt_routes(route, board_i, alight_i, routes, at),
    )


def _bus_option(c: Cand | TCand, leg: TaxiLeg, direct_fare: int, at: datetime, routes: list[BusRoute]) -> RouteOption:
    total = c.fare + leg.fare
    if isinstance(c, TCand):
        first = _bus_leg(c.a, c.a_board, c.a_alight, c.ride_a, c.walk_m, "", routes, at, c.walk_min)
        # walk_m = 환승 도보. 둘째 구간은 첫 구간을 다 타고 걸어서 닿은 뒤의 열차를 안내한다
        second = _bus_leg(c.b, c.b_board, c.b_alight, c.ride_b, c.tr_m, c.note, routes, at,
                          c.walk_min + c.wait_a + c.ride_a + c.tr_min, after_reach=True)
    else:
        first = _bus_leg(c.route, c.board_i, c.alight_i, c.ride_min, c.walk_m, c.note, routes, at, c.walk_min)
        second = None
    return RouteOption(
        kind="bus_taxi", total_fare=total, total_minutes=c.transit_min + leg.minutes,
        saved=max(0, direct_fare - total), bus=first, bus2=second, taxi=leg,
    )


def _picks(
    routes: list[BusRoute], origin: Place, dest: Place, at: datetime, direct_m: float, hubs: dict[str, str], closed: frozenset,
) -> dict[tuple, Cand | TCand]:
    """1) 노선마다 (가장 싼, 가장 빠른) 후보 → 2) 전체에서 최소비용·최단시간 후보 하나씩."""
    cands: list[Cand | TCand] = []
    for route, near in _boards(routes, origin):
        if route.is_running(at) and (pair := _route_candidates(route, near, dest, at, direct_m, hubs, closed)):
            cands.extend(pair)
    cands.extend(_transfer_cands(routes, origin, dest, at, direct_m, hubs, closed))
    if not cands:
        return {}
    fare = {id(c): c.est_fare(dest, at) for c in cands}
    return {c.key: c for c in (_pick_cheapest(cands, lambda c: fare[id(c)], lambda c: c.est_minutes()),
                               min(cands, key=lambda c: (c.est_minutes(), fare[id(c)])))}


def _boarding(c: Cand | TCand) -> list[tuple[str, str, int, int]]:
    """후보가 버스·열차에 타는 지점들: (노선 id, 정류장 id, 출발 후 그곳에 닿기까지 분, 배차 대기 분)."""
    if isinstance(c, TCand):
        return [(c.a.id, c.a.stops[c.a_board].id, c.walk_min, c.wait_a),
                (c.b.id, c.b.stops[c.b_board].id, c.walk_min + c.wait_a + c.ride_a + c.tr_min, c.wait_b)]
    return [(c.route.id, c.route.stops[c.board_i].id, c.walk_min, c.wait_min)]


def _missed(picks: dict, at: datetime) -> set[tuple[str, str]]:
    """고른 후보의 승차 지점 중, 당일 첫차·막차를 조회해 보니 탈 수 없는 곳(서울 버스만 조회한다)."""
    stops = {b for c in picks.values() for b in _boarding(c)}
    if not stops:
        return set()
    with ThreadPoolExecutor(max_workers=4) as pool:
        windows = list(pool.map(lambda s: (s, stop_window(s[0], s[1], at)), stops))
    now = at.hour * 60 + at.minute
    return {(rid, sid) for (rid, sid, reach, wait), w in windows if w and not catchable(*w, now + reach, wait)}


RECHECK_LIMIT = 3   # 막차가 지난 후보를 빼고 다시 고르는 횟수 상한(호출·응답 시간 보호)


def _confirmed_picks(
    routes: list[BusRoute], origin: Place, dest: Place, at: datetime, direct_m: float, hubs: dict[str, str],
) -> dict[tuple, Cand | TCand]:
    """DB 의 평일 시각으로 고른 뒤 당일 시각으로 확인한다. 탈 수 없는 것은 빼고 다시 고른다."""
    closed: set[tuple[str, str]] = set()
    for _ in range(RECHECK_LIMIT):
        picks = _picks(routes, origin, dest, at, direct_m, hubs, frozenset(closed))
        missed = _missed(picks, at)
        if not missed:
            return picks
        closed |= missed
    return {k: c for k, c in picks.items() if not any((rid, sid) in closed for rid, sid, *_ in _boarding(c))}


def search_night_route(
    origin: Place, dest: Place, depart_at: datetime | None, provider: BusProvider,
    directions: Directions | None = None,
) -> SearchResponse:
    at = depart_at or _now()
    direct_m = road_distance_m(origin.lat, origin.lng, dest.lat, dest.lng)
    if direct_m <= WALK_ONLY_M:  # 걸어갈 만한 거리면 걷기가 기본이다. 버스·택시는 찾지 않는다.
        walk = _taxi_leg(origin.name or "출발지", origin.lat, origin.lng, dest, at, allow_walk=True)
        only = RouteOption(kind="taxi", tags=["cheapest", "fastest"], total_fare=0, total_minutes=walk.minutes, saved=0, taxi=walk)
        return SearchResponse(options=[only], night_surcharge=night_multiplier(at))
    hubs = _hubs(provider)
    routes = provider.night_routes()

    picks = _confirmed_picks(routes, origin, dest, at, direct_m, hubs)

    # 3) 고른 후보와 택시만 타는 경우의 택시 구간만 실제 도로로 바로잡는다(최대 3번, 병렬)
    def direct_leg() -> TaxiLeg:
        return _taxi_leg(origin.name or "출발지", origin.lat, origin.lng, dest, at, directions=directions)

    def bus_leg(c: Cand | TCand) -> TaxiLeg:
        a = c.alight_stop
        return _taxi_leg(a.name, a.lat, a.lng, dest, at, allow_walk=True, directions=directions)

    with ThreadPoolExecutor(max_workers=8) as pool:
        f_direct = pool.submit(direct_leg)
        f_bus = [(c, pool.submit(bus_leg, c)) for c in picks.values()]
        # 버스 실시간 도착도 같은 때에 미리 받아 둔다(결과는 캐시에 남아 옵션을 만들 때 바로 쓰인다). 순서대로 받으면 구간 수만큼 느려진다.
        for r, i in {(id(r), i): (r, i) for c in picks.values() for r, i in _live_targets(c)}.values():
            pool.submit(arrival_at, r.stops[i].id, r.id)
        direct = f_direct.result()
        bus_taxi = [(c, f.result()) for c, f in f_bus]

    taxi_only = RouteOption(kind="taxi", total_fare=direct.fare, total_minutes=direct.minutes, saved=0, taxi=direct)
    options = [taxi_only, *(_bus_option(c, leg, direct.fare, at, routes) for c, leg in bus_taxi)]

    # 바로잡은 값으로 1등을 다시 정한다. 같은 옵션이 두 기준 모두 1등이면 하나로 합쳐 두 태그를 단다.
    cheapest = _pick_cheapest(options, lambda o: o.total_fare, lambda o: o.total_minutes)
    fastest = min(options, key=lambda o: (o.total_minutes, o.total_fare))
    cheapest.tags = ["cheapest"]
    if fastest is cheapest:
        cheapest.tags = ["cheapest", "fastest"]
        result = [cheapest]
    else:
        fastest.tags = ["fastest"]
        result = [cheapest, fastest]
    return SearchResponse(options=result, night_surcharge=night_multiplier(at))
