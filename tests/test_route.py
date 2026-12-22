from datetime import datetime

from fastapi.testclient import TestClient

from app.main import app
from app.taxi.fare import estimate_fare

from app.bus.provider import SampleBusProvider, get_provider
from app.taxi.directions import Road, get_directions

app.dependency_overrides[get_provider] = lambda: SampleBusProvider()
app.dependency_overrides[get_directions] = lambda: None   # 테스트에서는 실제 길찾기 API 를 부르지 않는다
client = TestClient(app)


def test_fare_night_surcharge():
    day = estimate_fare(10_000, datetime(2026, 1, 1, 14))
    night = estimate_fare(10_000, datetime(2026, 1, 1, 23, 30))
    assert night > day and abs(night / day - 1.4) < 0.05


def test_search_gangnam_to_guro():
    body = {
        "origin": {"name": "강남역", "lat": 37.4979, "lng": 127.0276},
        "destination": {"name": "구로디지털단지", "lat": 37.4852, "lng": 126.9015},
        "depart_at": "2026-12-18T00:30:00",
    }
    r = client.post("/v1/routes/search", json=body)
    assert r.status_code == 200
    opts = r.json()["options"]
    assert 1 <= len(opts) <= 2                                   # 최소비용·최단시간 두 가지만(같으면 하나)
    assert {t for o in opts for t in o["tags"]} == {"cheapest", "fastest"}
    assert any(o["kind"] == "bus_taxi" for o in opts)


GANGNAM_GURO = {
    "origin": {"name": "강남역", "lat": 37.4979, "lng": 127.0276},
    "destination": {"name": "구로디지털단지", "lat": 37.4852, "lng": 126.9015},
}


def test_no_night_bus_in_daytime():
    r = client.post("/v1/routes/search", json={**GANGNAM_GURO, "depart_at": "2026-12-18T14:00:00"})
    kinds = [o["kind"] for o in r.json()["options"]]
    assert kinds == ["taxi"]


def test_far_origin_excludes_bus():
    body = {
        "origin": {"name": "먼 곳", "lat": 37.30, "lng": 127.30},
        "destination": GANGNAM_GURO["destination"],
        "depart_at": "2026-12-18T00:30:00",
    }
    kinds = [o["kind"] for o in client.post("/v1/routes/search", json=body).json()["options"]]
    assert kinds == ["taxi"]


def test_최소비용은_최단시간보다_싸거나_같고_최단시간은_더_빠르거나_같다():
    opts = client.post("/v1/routes/search", json={**GANGNAM_GURO, "depart_at": "2026-12-18T00:30:00"}).json()["options"]
    cheap = next(o for o in opts if "cheapest" in o["tags"])
    fast = next(o for o in opts if "fastest" in o["tags"])
    assert cheap["total_fare"] <= fast["total_fare"]
    assert fast["total_minutes"] <= cheap["total_minutes"]


def test_버스_후_택시_구간은_출발지에서_택시만_탈_때보다_목적지에_가깝다():
    opts = client.post("/v1/routes/search", json={**GANGNAM_GURO, "depart_at": "2026-12-18T00:30:00"}).json()["options"]
    from app.core.geo import road_distance_m
    d = GANGNAM_GURO["destination"]; o = GANGNAM_GURO["origin"]
    direct = road_distance_m(o["lat"], o["lng"], d["lat"], d["lng"])
    for opt in opts:
        if opt["kind"] == "bus_taxi":
            t = opt["taxi"]
            assert road_distance_m(t["from_lat"], t["from_lng"], d["lat"], d["lng"]) < direct


def test_invalid_coordinates_rejected():
    body = {"origin": {"lat": 999, "lng": 0}, "destination": {"lat": 0, "lng": 0}}
    assert client.post("/v1/routes/search", json=body).status_code == 422


def test_목적지_바로_앞에서_내리면_택시_없이_도보():
    from app.route.search_night_route import _taxi_leg
    from app.route.schemas import Place
    from datetime import datetime
    dest = Place(name="판교역", lat=37.3948, lng=127.1112)
    near = _taxi_leg("판교역", 37.3950, 127.1110, dest, datetime(2026, 12, 22, 0, 40), allow_walk=True)
    assert near.walk and near.fare == 0 and near.deeplink == ""
    far = _taxi_leg("정자역", 37.3670, 127.1080, dest, datetime(2026, 12, 22, 0, 40), allow_walk=True)
    assert not far.walk and far.fare > 0
    # 택시만 타는 직행은 가까워도 택시로 취급(allow_walk 기본 False)
    assert not _taxi_leg("출발", 37.3950, 127.1110, dest, datetime(2026, 12, 22, 0, 40)).walk


def test_버스_구간에_지도용_좌표가_포함된다():
    r = client.post("/v1/routes/search", json={**GANGNAM_GURO, "depart_at": "2026-12-18T00:30:00"}).json()
    bus = next(o["bus"] for o in r["options"] if o["bus"])
    assert len(bus["path"]) == bus["stops"] + 1                      # 승차~하차 정류장 좌표
    assert [bus["board_lat"], bus["board_lng"]] == bus["path"][0]
    assert [bus["alight_lat"], bus["alight_lng"]] == bus["path"][-1]


def test_시계외_할증은_서울_경계를_넘을_때만_20퍼센트_더한다():
    from app.core.region import in_seoul
    day = datetime(2026, 1, 1, 14)
    base = estimate_fare(20_000, day)
    assert estimate_fare(20_000, day, cross_city=True) > base
    assert abs(estimate_fare(20_000, day, cross_city=True) / base - 1.2) < 0.03
    night = datetime(2026, 1, 1, 23, 30)   # 심야 40% + 시계외 20% = 60%
    assert abs(estimate_fare(20_000, night, cross_city=True) / base - 1.6) < 0.03
    assert in_seoul(37.4979, 127.0276) and in_seoul(37.4350, 126.9040)       # 강남역, 석수역
    assert not in_seoul(37.5392, 127.2148) and not in_seoul(37.4760, 126.8680)  # 하남시청, 광명 철산


def test_도로거리_보정은_짧은_거리일수록_크다():
    from app.core.geo import circuity
    assert circuity(2_000) == 1.37 and circuity(20_000) == 1.22
    assert circuity(2_000) > circuity(7_000) > circuity(20_000)


class FakeDirections:
    """길찾기 대역: 직선거리의 1.5배를 도로 거리로 돌려주고 호출 횟수를 센다."""
    def __init__(self, fail: bool = False, taxi_fare: int | None = None):
        self.calls = 0
        self.fail = fail
        self.taxi_fare = taxi_fare

    def road(self, a_lat, a_lng, b_lat, b_lng):
        from app.core.geo import haversine_m
        self.calls += 1
        if self.fail:
            return None
        d = int(haversine_m(a_lat, a_lng, b_lat, b_lng) * 1.5)
        return Road(distance_m=d, duration_s=600, path=((a_lat, a_lng), (b_lat, b_lng)), taxi_fare=self.taxi_fare)


FAR_FROM_STOP = {**GANGNAM_GURO, "destination": {"name": "구로 안쪽", "lat": 37.4650, "lng": 126.8850}}   # 구로디지털단지역에서 택시가 필요한 거리


def _search_with(directions):
    app.dependency_overrides[get_directions] = lambda: directions
    try:
        return client.post("/v1/routes/search", json={**FAR_FROM_STOP, "depart_at": "2026-12-18T00:30:00"}).json()
    finally:
        app.dependency_overrides[get_directions] = lambda: None


def test_길찾기가_있으면_택시_구간을_실제_도로_거리로_바로잡는다():
    fake = FakeDirections()
    r = _search_with(fake)
    taxis = [o["taxi"] for o in r["options"] if not o["taxi"]["walk"]]
    assert taxis and all(t["exact"] and len(t["path"]) == 2 for t in taxis)
    assert 1 <= fake.calls <= 3                                  # 검색 1번에 길찾기는 최대 3번(택시만 + 후보 2개)


def test_길찾기가_실패하면_추정값으로_그대로_보여준다():
    r = _search_with(FakeDirections(fail=True))
    assert r["options"] and all(not o["taxi"]["exact"] for o in r["options"])
    assert all(o["taxi"]["path"] == [] for o in r["options"])


def test_걸어갈_수_있으면_길찾기를_부르지_않는다():
    from datetime import datetime
    from app.route.schemas import Place
    from app.route.search_night_route import _taxi_leg
    fake = FakeDirections()
    leg = _taxi_leg("판교역", 37.3950, 127.1110, Place(name="판교역", lat=37.3948, lng=127.1112),
                    datetime(2026, 12, 22, 0, 40), allow_walk=True, directions=fake)
    assert leg.walk and fake.calls == 0


def test_api_fare_from_directions_is_final_without_extra_surcharge():
    day, night = datetime(2026, 12, 23, 14, 0), datetime(2026, 12, 23, 0, 30)
    assert estimate_fare(5000, day, api_fare=9200) == 9200            # 네이버 요금은 할증까지 반영된 값이라 그대로
    assert estimate_fare(5000, night, True, api_fare=9200) == 9200    # 심야·시계외여도 다시 얹지 않는다
    assert estimate_fare(5000, day, api_fare=9240) == 9200            # 100원 단위로만 맞춤
    assert estimate_fare(5000, day) == 7400                            # base_fare 없으면 기존 식


def test_택시_구간은_길찾기가_준_요금을_그대로_쓴다():
    from app.route.schemas import Place
    from app.route.search_night_route import _taxi_leg

    dest = Place(name="목적지", lat=37.51, lng=127.01)
    fake = FakeDirections(taxi_fare=9200)
    day = _taxi_leg("출발", 37.5, 127.0, dest, datetime(2026, 12, 23, 14, 0), directions=fake)
    night = _taxi_leg("출발", 37.5, 127.0, dest, datetime(2026, 12, 24, 0, 30), directions=fake)
    assert day.exact and day.fare == 9200 and night.fare == 9200


def test_네이버_길찾기_응답에서_택시요금을_읽고_없으면_None(tmp_path, monkeypatch):
    import httpx
    from app.taxi.directions import NaverDirections

    def fake_get(summary):
        def _get(url, **kw):
            body = {"code": 0, "route": {"traoptimal": [{"summary": summary, "path": [[127.0, 37.5], [127.01, 37.51]]}]}}
            return httpx.Response(200, json=body)
        return _get

    def make():
        return NaverDirections("id", "secret", 100, tmp_path / "usage.json")

    monkeypatch.setattr(httpx, "get", fake_get({"distance": 5000, "duration": 600000, "taxiFare": 9200}))
    r = make().road(37.5, 127.0, 37.51, 127.01)
    assert (r.distance_m, r.duration_s, r.taxi_fare) == (5000, 600, 9200)

    monkeypatch.setattr(httpx, "get", fake_get({"distance": 5000, "duration": 600000, "taxiFare": 0}))
    assert make().road(37.5, 127.0, 37.51, 127.01).taxi_fare is None


def test_버스_구간에_경유_정류장과_대체_버스가_들어_있다():
    opts = client.post("/v1/routes/search", json={**GANGNAM_GURO, "depart_at": "2026-12-18T00:30:00"}).json()["options"]
    bus = next(o["bus"] for o in opts if o["bus"])
    assert len(bus["stop_list"]) == bus["stops"] + 1
    assert bus["stop_list"][0]["name"] == bus["board"] and bus["stop_list"][-1]["name"] == bus["alight"]
    assert bus["route_name"] not in bus["alt_routes"] and len(bus["alt_routes"]) <= 5


def test_목적지가_1km_안이면_걷기가_기본이고_택시_옵션은_없다():
    body = {"origin": {"name": "판교역", "lat": 37.3950, "lng": 127.1110},
            "destination": {"name": "근처", "lat": 37.4010, "lng": 127.1110}}   # 직선 약 670m
    r = client.post("/v1/routes/search", json=body).json()
    assert len(r["options"]) == 1
    o = r["options"][0]
    assert o["taxi"]["walk"] and o["total_fare"] == 0 and o["bus"] is None
    assert set(o["tags"]) == {"cheapest", "fastest"}
    far = {**body, "destination": {"name": "먼 곳", "lat": 37.4300, "lng": 127.1110}}   # 약 3.9km
    assert not any(x["taxi"]["walk"] and x["bus"] is None for x in client.post("/v1/routes/search", json=far).json()["options"])


def _line(rid, name, fare, pts, kind="subway", first=None, last=None):
    from app.bus.models import BusRoute, Stop
    stops = tuple(Stop(f"{rid}-{i}", n, lat, lng, first_min=first, last_min=last) for i, (n, lat, lng) in enumerate(pts))
    return BusRoute(rid, name, fare, stops, avg_stop_minutes=2.0, interval_min=6, service_start_min=0, service_end_min=1439, kind=kind)


def _transfer_world(b_last=None):
    # 출발지 → (A선) → 환승역 → (B선) → 목적지 근처. A선만으로는 목적지에 가까워지지 않는다.
    a = _line("A", "가선", 1550, [("출발역", 37.500, 127.000), ("중간역", 37.500, 127.030), ("환승역", 37.500, 127.060)])
    b = _line("B", "나선", 1550, [("환승역", 37.5003, 127.0602), ("나중간역", 37.530, 127.0602), ("도착역", 37.560, 127.0602)],
              first=b_last and 0, last=b_last)
    return [a, b]


def _search_world(routes, at="2026-12-22T13:00:00+09:00"):
    from app.bus.provider import StaticBusProvider
    from app.route.schemas import Place
    from app.route.search_night_route import clear_hub_cache, search_night_route
    clear_hub_cache()
    return search_night_route(Place(name="출발", lat=37.5002, lng=127.0000), Place(name="목적지", lat=37.5605, lng=127.0602),
                              datetime.fromisoformat(at), StaticBusProvider(routes))


def test_환승하면_두_번째_노선이_결과에_들어_있고_요금은_큰_쪽_하나만_받는다():
    r = _search_world(_transfer_world())
    o = next(x for x in r.options if x.bus2 is not None)
    assert [o.bus.route_name, o.bus2.route_name] == ["가선", "나선"]
    assert o.bus.alight == "환승역" and o.bus2.board == "환승역" and o.bus2.alight == "도착역"
    assert o.bus2.walk_m > 0                       # 환승 도보 거리
    assert o.total_fare == 1550 + o.taxi.fare       # 환승 할인: 기본요금을 한 번만
    assert o.taxi.walk                              # 도착역이 목적지 바로 앞


def test_환승할_노선의_막차가_지났으면_환승하지_않는다():
    r = _search_world(_transfer_world(b_last=12 * 60))   # B선 막차 12:00, 지금 13:00
    assert all(x.bus2 is None for x in r.options)


def test_최소비용은_300원_이내_요금_차이면_더_빠른_쪽을_고른다():
    from app.route.search_night_route import _pick_cheapest
    items = [(1500, 107), (1550, 65), (4000, 30)]
    assert _pick_cheapest(items, lambda i: i[0], lambda i: i[1]) == (1550, 65)


def _sched_route(departs):
    from app.bus.models import BusRoute, Stop
    stops = (Stop("a", "출발역", 37.5, 127.0, first_min=300, last_min=1560, departs=tuple(departs)), Stop("b", "도착역", 37.5, 127.03))
    return BusRoute("T", "테스트선", 1550, stops, interval_min=6, kind="subway")


def test_schedule_picks_next_trains_after_reaching_stop():
    from app.route.search_night_route import _schedule
    at = datetime.fromisoformat("2026-12-22T23:30:00+09:00")
    # 23:30 현재, 정류소까지 5분 → 23:35 이후 열차부터. 23:33 열차는 놓친다.
    route = _sched_route([23 * 60 + 33, 23 * 60 + 38, 23 * 60 + 46, 24 * 60 + 5, 24 * 60 + 20, 24 * 60 + 40])
    s = _schedule(route, 0, at, 5, after_reach=True)
    assert s["schedule_kind"] == "timetable"
    assert s["next_times"] == ["23:38", "23:46", "00:05", "00:20"]
    assert s["eta_min"] == 8
    # 첫 구간은 걷는 시간과 상관없이 지금 이 역에 오는 열차 기준이다
    now_based = _schedule(route, 0, at, 5)
    assert now_based["next_times"][0] == "23:33" and now_based["eta_min"] == 3 and now_based["eta_sec"] == 180
    assert s["first_time"] == "05:00" and s["last_time"] == "02:00"


def test_schedule_after_midnight_uses_next_day_scale():
    from app.route.search_night_route import _schedule
    at = datetime.fromisoformat("2026-12-23T00:10:00+09:00")   # 새벽 0시 10분 = 시간표상 24:10
    s = _schedule(_sched_route([23 * 60 + 50, 24 * 60 + 5, 24 * 60 + 15, 24 * 60 + 35]), 0, at, 0)
    assert s["next_times"] == ["00:15", "00:35"] and s["eta_min"] == 5


def test_schedule_without_timetable_falls_back_to_interval():
    from app.route.search_night_route import _schedule
    at = datetime.fromisoformat("2026-12-22T23:30:00+09:00")
    s = _schedule(_sched_route([]), 0, at, 3)
    assert s["schedule_kind"] == "interval" and s["next_times"] == [] and s["eta_min"] is None and s["interval_min"] == 6


def test_live_arrival_attached_for_seoul_bus_only(monkeypatch):
    from app.bus import arrival
    from app.bus.models import BusRoute, Stop
    from app.route import search_night_route as m
    monkeypatch.setattr(m, "arrival_at", lambda sid, rid: arrival.Arrival(240, 720, "") if (sid, rid) == ("118000021", "100100410") else None)
    bus = BusRoute("100100410", "502", 1550, (Stop("118000021", "가", 37.5, 127.0), Stop("x", "나", 37.5, 127.03)), kind="regular")
    assert m._live(bus, 0) == dict(live=True, live_sec1=240, live_sec2=720, live_note="")
    sub = BusRoute("S1", "2호선", 1550, bus.stops, kind="subway")
    gg = BusRoute("G1", "6000", 2800, bus.stops, kind="regular")
    assert m._live(sub, 0) == {} and m._live(gg, 0) == {}
    other = BusRoute("999", "999", 1550, bus.stops, kind="regular")
    assert m._live(other, 0) == {}   # 못 받으면 빈 값 → 배차 간격 안내


def test_arrival_parse_and_fallback(monkeypatch):
    from app.bus import arrival
    arrival._cache.clear()
    monkeypatch.setattr(arrival.config, "ARRIVAL_KEY", "k")
    class R:
        def raise_for_status(self): pass
        def json(self): return {"msgBody": {"itemList": [
            {"busRouteId": "1", "exps1": "258", "exps2": "763", "arrmsg1": "4분18초후"},
            {"busRouteId": "2", "exps1": "0", "exps2": "0", "arrmsg1": "운행종료"}]}}
    monkeypatch.setattr(arrival.httpx, "get", lambda *a, **k: R())
    assert arrival.arrival_at("s", "1") == arrival.Arrival(258, 763, "")
    assert arrival.arrival_at("s", "2") == arrival.Arrival(None, None, "운행종료")
    assert arrival.arrival_at("s", "3") is None
    arrival._cache.clear()
    def boom(*a, **k): raise arrival.httpx.ConnectError("x")
    monkeypatch.setattr(arrival.httpx, "get", boom)
    assert arrival.arrival_at("s", "1") is None
