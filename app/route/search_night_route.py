"""핵심 유스케이스: 대중교통으로 목적지 가까이 간 뒤 남은 구간만 택시로 가는 경로 탐색.

돈이 부족한 사용자가 택시비를 줄이는 것이 목적이라 결과는 두 가지만 낸다: 최소비용 / 최단시간.
1) 노선마다 '이 노선에서 가장 싼 하차 지점'과 '가장 빠른 하차 지점'을 직선 기반 추정으로 고른다(외부 호출 없음).
2) 노선들 중 최소비용·최단시간 하나씩만 뽑는다(+택시만 타는 경우).
3) 그 몇 개의 택시 구간만 길찾기로 실제 도로 거리를 받아 요금을 바로잡고, 그 값으로 1등을 다시 정한다.
"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import quote
from zoneinfo import ZoneInfo

from app.bus.hubs import NO_STOP, alight_note, build_index
from app.bus.models import BusRoute, in_window
from app.bus.provider import BusProvider
from app.core.geo import haversine_m, road_distance_m
from app.core.region import in_seoul
from app.taxi.directions import Directions
from app.taxi.fare import estimate_fare, estimate_minutes, night_multiplier

from .schemas import BusLeg, Place, RouteOption, SearchResponse, TaxiLeg

MAX_WALK_M = 800        # 승차 정류장까지 허용 도보
WALK_M_PER_MIN = 70
MAX_RIDE_MIN = 100      # 버스 탑승 상한
MAX_RIDE_STOPS = 80
WALK_ONLY_M = 500       # 내린 곳이 목적지에서 이 거리 안이면 택시 없이 걸어간다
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
    day_fare = road.taxi_fare if road else None
    cross_city = in_seoul(a_lat, a_lng) != in_seoul(dest.lat, dest.lng)
    link = f"kakaot://launch?type=taxi&origin={a_lat},{a_lng}&dest={dest.lat},{dest.lng}"
    return TaxiLeg(
        from_name=name, from_lat=a_lat, from_lng=a_lng,
        distance_m=int(d), minutes=estimate_minutes(d), fare=estimate_fare(d, at, cross_city, day_fare),
        deeplink=link + f"&dest_name={quote(dest.name)}",
        exact=road is not None, path=[list(p) for p in road.path] if road else [],
    )


_hub_cache: dict[int, dict[str, str]] = {}


def clear_hub_cache() -> None:
    _hub_cache.clear()


def _hubs(provider: BusProvider) -> dict[str, str]:
    key = id(provider)
    if key not in _hub_cache:
        _hub_cache[key] = build_index(provider.night_routes())
    return _hub_cache[key]


@dataclass(frozen=True)
class Cand:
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
    def walk_min(self) -> int:
        return round(self.walk_m / WALK_M_PER_MIN)

    def last_leg_min(self) -> int:
        return max(1, round(self.taxi_m / WALK_M_PER_MIN)) if self.taxi_m <= WALK_ONLY_M else estimate_minutes(self.taxi_m)

    def est_minutes(self) -> int:
        return self.walk_min + self.wait_min + self.ride_min + self.last_leg_min()

    def est_fare(self, dest: Place, at: datetime) -> int:
        if self.taxi_m <= WALK_ONLY_M:
            return self.route.fare
        a = self.route.stops[self.alight_i]
        return self.route.fare + estimate_fare(self.taxi_m, at, in_seoul(a.lat, a.lng) != in_seoul(dest.lat, dest.lng))


def _route_candidates(
    route: BusRoute, origin: Place, dest: Place, at: datetime, direct_m: float, hubs: dict[str, str],
) -> tuple[Cand, Cand] | None:
    """이 노선의 (가장 싼 후보, 가장 빠른 후보). 탈 수 없으면 None."""
    stops = route.stops
    boards = [
        (i, w) for i, s in enumerate(stops)
        if not NO_STOP.search(s.name)  # 이 버스가 서지 않는 정류장에서는 탈 수 없다
        and (w := haversine_m(origin.lat, origin.lng, s.lat, s.lng)) <= MAX_WALK_M
    ]
    if not boards:
        return None
    wait = route.interval_min // 2
    cheapest: tuple[tuple, Cand] | None = None
    fastest: tuple[tuple, Cand] | None = None
    for board_i, walk in boards:
        walk_min = round(walk / WALK_M_PER_MIN)
        b = stops[board_i]
        if b.first_min is not None and b.last_min is not None:
            # 걸어서 닿는 시각에 이미 막차가 지났거나 첫차 전이면 탈 수 없다
            if not in_window(b.first_min, b.last_min, (at.hour * 60 + at.minute + walk_min) % 1440):
                continue
        for j in range(board_i + 1, min(len(stops), board_i + 1 + MAX_RIDE_STOPS)):
            ride_min = round((j - board_i) * route.avg_stop_minutes)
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
                k_cheap = (round(d / 131), c.est_minutes())   # 택시 요금은 131m 마다 100원 → 가까울수록 싸다
                k_fast = (c.est_minutes(), round(d / 131))
                if cheapest is None or k_cheap < cheapest[0]:
                    cheapest = (k_cheap, c)
                if fastest is None or k_fast < fastest[0]:
                    fastest = (k_fast, c)
            if s.is_turn:
                break  # 회차 지점을 지나서는 내리지 않는다
    return (cheapest[1], fastest[1]) if cheapest and fastest else None


def _bus_option(c: Cand, leg: TaxiLeg, direct_fare: int, at: datetime) -> RouteOption:
    stops = c.route.stops
    total = c.route.fare + leg.fare
    return RouteOption(
        kind="bus_taxi",
        total_fare=total,
        total_minutes=c.walk_min + c.wait_min + c.ride_min + leg.minutes,
        saved=max(0, direct_fare - total),
        bus=BusLeg(
            route_name=c.route.name, board=stops[c.board_i].name, alight=stops[c.alight_i].name,
            direction=stops[c.board_i].direction, alight_note=c.note,
            stops=c.alight_i - c.board_i, minutes=c.ride_min, fare=c.route.fare,
            wait_minutes=c.wait_min, walk_m=int(c.walk_m),
            board_lat=stops[c.board_i].lat, board_lng=stops[c.board_i].lng,
            alight_lat=stops[c.alight_i].lat, alight_lng=stops[c.alight_i].lng,
            path=[(s.lat, s.lng) for s in stops[c.board_i : c.alight_i + 1]],
        ),
        taxi=leg,
    )


def search_night_route(
    origin: Place, dest: Place, depart_at: datetime | None, provider: BusProvider,
    directions: Directions | None = None,
) -> SearchResponse:
    at = depart_at or datetime.now(KST)
    direct_m = road_distance_m(origin.lat, origin.lng, dest.lat, dest.lng)
    hubs = _hubs(provider)
    routes = provider.night_routes()
    in_service = any(r.is_running(at) for r in routes)

    # 1) 노선마다 (가장 싼, 가장 빠른) 후보 → 2) 전체에서 최소비용·최단시간 후보 하나씩
    cands: list[Cand] = []
    for route in routes:
        if route.is_running(at) and (pair := _route_candidates(route, origin, dest, at, direct_m, hubs)):
            cands.extend(pair)
    picks: dict[tuple, Cand] = {}
    if cands:
        for c in (min(cands, key=lambda c: (c.est_fare(dest, at), c.est_minutes())),
                  min(cands, key=lambda c: (c.est_minutes(), c.est_fare(dest, at)))):
            picks[(c.route.id, c.board_i, c.alight_i)] = c

    # 3) 고른 후보와 택시만 타는 경우의 택시 구간만 실제 도로로 바로잡는다(최대 3번, 병렬)
    def direct_leg() -> TaxiLeg:
        return _taxi_leg(origin.name or "출발지", origin.lat, origin.lng, dest, at, directions=directions)

    def bus_leg(c: Cand) -> TaxiLeg:
        a = c.route.stops[c.alight_i]
        return _taxi_leg(a.name, a.lat, a.lng, dest, at, allow_walk=True, directions=directions)

    with ThreadPoolExecutor(max_workers=3) as pool:
        f_direct = pool.submit(direct_leg)
        f_bus = [(c, pool.submit(bus_leg, c)) for c in picks.values()]
        direct = f_direct.result()
        bus_taxi = [(c, f.result()) for c, f in f_bus]

    taxi_only = RouteOption(kind="taxi", total_fare=direct.fare, total_minutes=direct.minutes, saved=0, taxi=direct)
    options = [taxi_only, *(_bus_option(c, leg, direct.fare, at) for c, leg in bus_taxi)]

    # 바로잡은 값으로 1등을 다시 정한다. 같은 옵션이 두 기준 모두 1등이면 하나로 합쳐 두 태그를 단다.
    cheapest = min(options, key=lambda o: (o.total_fare, o.total_minutes))
    fastest = min(options, key=lambda o: (o.total_minutes, o.total_fare))
    cheapest.tags = ["cheapest"]
    if fastest is cheapest:
        cheapest.tags = ["cheapest", "fastest"]
        result = [cheapest]
    else:
        fastest.tags = ["fastest"]
        result = [cheapest, fastest]
    return SearchResponse(options=result, night_surcharge=night_multiplier(at), bus_in_service=in_service)
