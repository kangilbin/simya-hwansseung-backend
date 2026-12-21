"""핵심 유스케이스: 심야 버스+택시 환승 경로 탐색 (한 흐름으로 읽히도록 유지)."""
from datetime import datetime
from urllib.parse import quote
from zoneinfo import ZoneInfo

from app.bus.models import BusRoute, in_window
from app.bus.hubs import alight_note, build_index
from app.bus.provider import BusProvider
from app.core.geo import haversine_m, road_distance_m
from app.taxi.fare import estimate_fare, estimate_minutes, night_multiplier

from .schemas import BusLeg, Place, RouteOption, SearchResponse, TaxiLeg

MAX_WALK_M = 800        # 승차 정류장까지 허용 도보
WALK_M_PER_MIN = 70
TIME_VALUE_WON_PER_MIN = 20   # 하차 지점 선택 시 시간의 금전 환산(분당)
MAX_RIDE_MIN = 100      # 버스 탑승 상한
MAX_RIDE_STOPS = 80
MAX_BUS_OPTIONS = 5     # 화면에 보여줄 버스 환승안 수
KST = ZoneInfo("Asia/Seoul")


def _taxi_leg(name: str, a_lat: float, a_lng: float, dest: Place, at: datetime) -> TaxiLeg:
    d = road_distance_m(a_lat, a_lng, dest.lat, dest.lng)
    link = (
        f"kakaot://launch?type=taxi&origin={a_lat},{a_lng}&dest={dest.lat},{dest.lng}"
    )
    return TaxiLeg(
        from_name=name,
        from_lat=a_lat,
        from_lng=a_lng,
        distance_m=int(d),
        minutes=estimate_minutes(d),
        fare=estimate_fare(d, at),
        deeplink=link + f"&dest_name={quote(dest.name)}",
    )


_hub_cache: dict[int, dict[str, str]] = {}


def clear_hub_cache() -> None:
    _hub_cache.clear()


def _hubs(provider: BusProvider) -> dict[str, str]:
    key = id(provider)
    if key not in _hub_cache:
        _hub_cache[key] = build_index(provider.night_routes())
    return _hub_cache[key]


def _best_bus_option(
    route: BusRoute, origin: Place, dest: Place, at: datetime, taxi_only_fare: int,
    hubs: dict[str, str],
) -> RouteOption | None:
    stops = route.stops
    # 승차 후보: 도보 한도 내 모든 정류장 (노선이 왕복 순환 목록이라 가장 가까운 1곳만 보면 안 된다)
    boards = [
        (i, w)
        for i, s in enumerate(stops)
        if (w := haversine_m(origin.lat, origin.lng, s.lat, s.lng)) <= MAX_WALK_M
    ]
    if not boards:
        return None

    wait = route.interval_min // 2
    best: tuple[float, RouteOption] | None = None
    for board_i, walk in boards:
        walk_min = round(walk / WALK_M_PER_MIN)
        board = stops[board_i]
        if board.first_min is not None and board.last_min is not None:
            # 걸어서 이 정류소에 닿는 시각에 이미 막차가 지났거나 첫차 전이면 탈 수 없다
            if not in_window(board.first_min, board.last_min, (at.hour * 60 + at.minute + walk_min) % 1440):
                continue
        last = min(len(stops), board_i + 1 + MAX_RIDE_STOPS)
        for j in range(board_i + 1, last):
            ride_min = round((j - board_i) * route.avg_stop_minutes)
            if ride_min > MAX_RIDE_MIN:
                break
            note = alight_note(stops[j], hubs)
            if note is None:
                if stops[j].is_turn:
                    break
                continue  # 차고지·단지 앞 등 내리면 안 되는 곳
            leg = _taxi_leg(stops[j].name, stops[j].lat, stops[j].lng, dest, at)
            total = route.fare + leg.fare
            saved = taxi_only_fare - total
            if leg.fare >= taxi_only_fare:
                # 버스를 타도 목적지에 가까워지지 않는 곳(택시 요금이 그대로이거나 더 나옴)은 제외.
                # 절약액은 기준이 아니다: 더 비싸더라도 버스로 갈 수 있는 데까지 가는 방법을 보여준다.
                if stops[j].is_turn:
                    break
                continue
            minutes = walk_min + wait + ride_min + leg.minutes
            score = total + minutes * TIME_VALUE_WON_PER_MIN  # 시간도 비용으로 환산
            if best is None or score < best[0]:
                best = (
                    score,
                    RouteOption(
                        kind="bus_taxi",
                        total_fare=total,
                        total_minutes=minutes,
                        saved=saved,
                        bus=BusLeg(
                            route_name=route.name,
                            board=stops[board_i].name,
                            alight=stops[j].name,
                            direction=stops[board_i].direction,
                            alight_note=note,
                            stops=j - board_i,
                            minutes=ride_min,
                            fare=route.fare,
                            wait_minutes=wait,
                            walk_m=int(walk),
                        ),
                        taxi=leg,
                    ),
                )
            if stops[j].is_turn:
                break  # 회차 지점을 지나서는 내리지 않는다
    return best[1] if best else None


def merge_same_alight(options: list[RouteOption]) -> list[RouteOption]:
    """같은 정류장에서 내리는 옵션은 가장 싼 하나로 합치고, 나머지 노선 이름은 also_routes 에 남긴다."""
    ordered = sorted(options, key=lambda o: (o.total_fare, o.total_minutes))
    kept: dict[str, RouteOption] = {}
    for opt in ordered:
        bus = opt.bus
        if bus is None:
            continue
        first = kept.get(bus.alight)
        if first is None:
            kept[bus.alight] = opt
        elif first.bus is not None and bus.route_name not in first.bus.also_routes:
            first.bus.also_routes.append(bus.route_name)
    return list(kept.values())


def search_night_route(
    origin: Place, dest: Place, depart_at: datetime | None, provider: BusProvider
) -> SearchResponse:
    at = depart_at or datetime.now(KST)

    direct = _taxi_leg(origin.name or "출발지", origin.lat, origin.lng, dest, at)
    hubs = _hubs(provider)
    bus_options: list[RouteOption] = []
    for route in provider.night_routes():
        if not route.is_running(at):
            continue
        opt = _best_bus_option(route, origin, dest, at, direct.fare, hubs)
        if opt:
            bus_options.append(opt)
    bus_options = merge_same_alight(bus_options)
    # 택시만 타는 것보다 비싸고 시간도 더 걸리면 고를 이유가 없다(절약액이 기준이 아니라 '모든 면에서 더 나쁜 것'만 제외)
    bus_options = [
        o for o in bus_options
        if not (o.total_fare >= direct.fare and o.total_minutes >= direct.minutes)
    ]
    options = [
        RouteOption(
            kind="taxi", total_fare=direct.fare, total_minutes=direct.minutes, saved=0, taxi=direct
        ),
        *bus_options[:MAX_BUS_OPTIONS],
    ]

    options.sort(key=lambda o: o.total_fare)
    in_service = any(r.is_running(at) for r in provider.night_routes())
    return SearchResponse(
        options=options, night_surcharge=night_multiplier(at), bus_in_service=in_service
    )
