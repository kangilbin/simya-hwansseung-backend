from datetime import datetime, timedelta

from fastapi.testclient import TestClient

from app.main import app
from app.taxi.fare import estimate_fare

from app.bus.models import BusRoute, Stop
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
    at = datetime.now(m.KST)
    bus = BusRoute("100100410", "502", 1550, (Stop("118000021", "가", 37.5, 127.0), Stop("x", "나", 37.5, 127.03)), kind="regular")
    assert m._live(bus, 0, 1, [], at) == dict(live=True, live_sec1=240, live_sec2=720, live_note="")
    monkeypatch.setattr(m.config, "SUBWAY_LIVE", False)
    sub = BusRoute("S1", "2호선", 1550, bus.stops, kind="subway")
    assert m._live(sub, 0, 1, [], at) == {}   # 꺼 둔 상태에서는 지하철에 붙이지 않는다
    other = BusRoute("999", "999", 1550, bus.stops, kind="regular")
    assert m._live(other, 0, 1, [], at) == {}   # 못 받으면 빈 값 → 배차 간격 안내


def test_arrival_parse_and_fallback(monkeypatch):
    from app.bus import arrival
    arrival._cache.clear()
    monkeypatch.setattr(arrival.config, "SERVICE_KEY", "k")
    class R:
        def raise_for_status(self): pass
        def json(self): return {"msgHeader": {"headerCd": "0"}, "msgBody": {"itemList": [
            {"stId": "s", "exps1": "258", "exps2": "763", "arrmsg1": "4분18초후"},
            {"stId": "t", "exps1": "0", "exps2": "0", "arrmsg1": "운행종료"}]}}
    monkeypatch.setattr(arrival.httpx, "get", lambda *a, **k: R())
    assert arrival.arrival_at("s", "1") == arrival.Arrival(258, 763, "")
    assert arrival.arrival_at("t", "1") == arrival.Arrival(None, None, "운행종료")
    assert arrival.arrival_at("u", "1") is None
    arrival._cache.clear()
    def boom(*a, **k): raise arrival.httpx.ConnectError("x")
    monkeypatch.setattr(arrival.httpx, "get", boom)
    assert arrival.arrival_at("s", "1") is None


def test_arrival_endpoint(monkeypatch):
    from app.bus import arrival, router as r
    monkeypatch.setattr(r, "arrival_at", lambda s, rt: arrival.Arrival(90, 600, "") if rt == "A" else None)
    c = TestClient(app)
    assert c.get("/v1/stops/arrival", params={"stop_id": "s", "route_id": "A"}).json() == {"live": True, "sec1": 90, "sec2": 600, "note": ""}
    assert c.get("/v1/stops/arrival", params={"stop_id": "s", "route_id": "Z"}).json()["live"] is False


def test_schedule_uses_weekend_table_on_weekend_and_holiday():
    from app.bus.models import BusRoute, Stop
    from app.route.search_night_route import _schedule, is_weekend_service
    wd, we = (23 * 60 + 40, 24 * 60 + 5), (23 * 60 + 50, 24 * 60 + 20)
    route = BusRoute("T", "t", 1550, (Stop("a", "역", 37.5, 127.0, departs=wd, departs_we=we), Stop("b", "끝", 37.5, 127.03)), kind="subway")
    kst = lambda s: datetime.fromisoformat(s + "+09:00")
    assert not is_weekend_service(kst("2026-12-22T23:30:00"))        # 화요일
    assert not is_weekend_service(kst("2026-12-26T23:30:00"))        # 토요일은 평일 시간표
    assert is_weekend_service(kst("2026-12-27T23:30:00"))            # 일요일
    assert is_weekend_service(kst("2026-12-25T10:00:00"))            # 성탄절(공휴일)
    assert not is_weekend_service(kst("2026-12-19T00:30:00"))        # 토요일 새벽 = 금요일 밤 운행의 연장
    assert is_weekend_service(kst("2026-12-26T00:30:00"))            # 전날(금)이 성탄절이면 공휴일 운행의 연장
    assert is_weekend_service(kst("2026-12-28T00:30:00"))            # 월요일 새벽 = 일요일 밤 운행의 연장
    s = _schedule(route, 0, kst("2026-12-22T23:30:00"), 0)
    assert s["day_type"] == "weekday" and s["next_times"][0] == "23:40"
    s = _schedule(route, 0, kst("2026-12-27T23:30:00"), 0)
    assert s["day_type"] == "weekend" and s["next_times"][0] == "23:50" and s["last_time"] == "00:20"
    # 주말 시간표가 없는 역은 평일 시간표를 쓴다
    no_we = BusRoute("T", "t", 1550, (Stop("a", "역", 37.5, 127.0, departs=wd), Stop("b", "끝", 37.5, 127.03)), kind="subway")
    assert _schedule(no_we, 0, kst("2026-12-27T23:30:00"), 0)["day_type"] == "weekday"


def test_weekend_table_without_late_trains_falls_back_to_weekday():
    from app.bus.models import BusRoute, Stop
    from app.route.search_night_route import _schedule
    route = BusRoute("T", "t", 1550, (Stop("a", "역", 37.5, 127.0, departs=(23 * 60 + 40, 24 * 60 + 10), departs_we=(23 * 60 + 5,)), Stop("b", "끝", 37.5, 127.03)), kind="subway")
    s = _schedule(route, 0, datetime.fromisoformat("2026-12-27T23:30:00+09:00"), 0)   # 일요일 밤: 주말 시간표는 23:05에 끝남
    assert s["day_type"] == "weekday" and s["next_times"] == ["23:40", "00:10"]


def test_gyeonggi_arrival_parse(monkeypatch):
    from app.bus import arrival
    arrival._cache.clear()
    monkeypatch.setattr(arrival.config, "SERVICE_KEY", "k")
    class R:
        def raise_for_status(self): pass
        def json(self): return {"response": {"msgBody": {"busArrivalList": [
            {"routeId": 200000023, "predictTime1": 10, "predictTime2": 23, "predictTimeSec1": 669, "predictTimeSec2": 1383, "flag": "PASS"},
            {"routeId": 241007077, "predictTime1": 83, "predictTime2": "", "predictTimeSec1": 5055, "predictTimeSec2": "", "flag": "RUN"},
            {"routeId": 111, "predictTime1": "", "predictTime2": "", "flag": "STOP"}]}}}
    called = {}
    monkeypatch.setattr(arrival.httpx, "get", lambda url, params=None, **k: called.update(p=params, u=url) or R())
    assert arrival.arrival_at("G202000208", "G200000023") == arrival.Arrival(669, 1383, "")
    assert called["p"]["stationId"] == "202000208" and "6410000" in called["u"]
    assert arrival.arrival_at("G202000208", "G241007077") == arrival.Arrival(5055, None, "")
    assert arrival.arrival_at("G202000208", "G111") == arrival.Arrival(None, None, "운행종료")
    assert arrival.arrival_at("G202000208", "G999") is None


def test_stop_open_uses_weekend_window_on_sunday_only():
    from app.bus.models import Stop
    from app.route.search_night_route import _stop_open
    st = Stop("a", "역", 37.5, 127.0, first_min=5 * 60, last_min=60, departs=(5 * 60, 25 * 60), departs_we=(5 * 60 + 30, 24 * 60 + 7))
    assert _stop_open(st, 24 * 60 + 40)                    # 평일: 00:40 아직 운행(막차 01:00)
    assert not _stop_open(st, 24 * 60 + 40, weekend=True)  # 일요일·공휴일: 막차 00:07 이라 끝남
    assert _stop_open(Stop("b", "역", 37.5, 127.0, first_min=5 * 60, last_min=60), 24 * 60 + 40, weekend=True)  # 주말 시간표가 없으면 평일 창


def test_arrival_failure_is_not_retried_immediately(monkeypatch):
    from app.bus import arrival
    arrival._cache.clear(); arrival._failed.clear()
    monkeypatch.setattr(arrival.config, "SERVICE_KEY", "k")
    n = {"calls": 0}
    def boom(*a, **k):
        n["calls"] += 1
        raise arrival.httpx.ConnectError("x")
    monkeypatch.setattr(arrival.httpx, "get", boom)
    assert arrival.arrival_at("s1", "1") is None and arrival.arrival_at("s2", "1") is None
    assert n["calls"] == 1   # 두 번째는 실패 직후라 부르지 않는다
    arrival._failed.clear()


def test_bus_uses_day_specific_window_on_weekend_and_holiday():
    from app.bus.models import Stop
    from app.route.search_night_route import _stop_open, service_day
    kst = lambda s: datetime.fromisoformat(s + "+09:00")
    assert service_day(kst("2026-12-26T23:30:00")) == "sat"
    assert service_day(kst("2026-12-27T00:30:00")) == "sat"   # 일요일 새벽 = 토요일 밤 운행
    assert service_day(kst("2026-12-27T23:30:00")) == "sun"
    assert service_day(kst("2026-12-25T23:30:00")) == "hol"
    st = Stop("a", "정류장", 37.5, 127.0, first_min=5 * 60, last_min=23 * 60 + 50,
              day_windows=(("sun", 6 * 60, 23 * 60),))
    at = 23 * 60 + 30
    assert _stop_open(st, at)
    assert not _stop_open(st, at, day="sun")
    assert not _stop_open(st, at, day="hol")   # 공휴일 값이 없으면 일요일 값
    assert _stop_open(st, at, day="sat")       # 토요일 값이 없으면 평일 값


def test_seoul_day_window_is_fetched_once_and_kept(monkeypatch):
    from app.bus import arrival
    monkeypatch.setattr(arrival.config, "SERVICE_KEY", "k")
    calls = []
    class R:
        def raise_for_status(self): pass
        def json(self): return {"msgHeader": {"headerCd": "0"}, "msgBody": {"itemList": [
            {"stId": "s", "firstTm": "20261229042900", "lastTm": "20261230003400"},
            {"stId": "same", "firstTm": "20261229114800", "lastTm": "20261229114800"}]}}
    monkeypatch.setattr(arrival.httpx, "get", lambda *a, **k: calls.append(1) or R())
    now = datetime.now(arrival.KST)
    assert arrival.stop_window("100", "s", now) == (4 * 60 + 29, 34)
    arrival._cache.clear()
    arrival._windows.clear()                              # 서버를 다시 켜도 파일에서 읽는다
    assert arrival.stop_window("100", "s", now) == (4 * 60 + 29, 34)
    assert arrival.stop_window("100", "same", now) is None   # 첫차=막차는 쓰지 않는다
    assert arrival.stop_window("G1", "s", now) is None
    assert arrival.stop_window("100", "s", now + timedelta(days=3)) is None   # 다른 날은 모른다
    assert len(calls) == 1


def test_search_drops_bus_whose_last_bus_has_left_today(monkeypatch):
    from app.route import search_night_route as m
    at = datetime.now(m.KST)
    class C:
        def __init__(self, rid): self.key = rid
    closed_seen = []
    def picks(*args):
        closed = args[-1]
        closed_seen.append(closed)
        return {} if ("1", "a") in closed else {"1": C("1")}
    monkeypatch.setattr(m, "_picks", picks)
    monkeypatch.setattr(m, "_boarding", lambda c: [(c.key, "a", 0, 0)])
    now = at.hour * 60 + at.minute
    monkeypatch.setattr(m, "stop_window", lambda *a: ((now - 120) % 1440, (now - 60) % 1440))
    assert m._confirmed_picks([], None, None, at, 0, {}) == {}
    assert len(closed_seen) == 2
    monkeypatch.setattr(m, "stop_window", lambda *a: ((now - 60) % 1440, (now + 60) % 1440))
    assert list(m._confirmed_picks([], None, None, at, 0, {})) == ["1"]


def test_alt_routes_skips_other_patterns_with_the_same_name():
    from app.bus.models import BusRoute, Stop
    from app.route.search_night_route import _alt_routes
    stops = (Stop("a", "가", 37.5, 127.0), Stop("b", "나", 37.5, 127.03))
    make = lambda rid, name: BusRoute(rid, name, 1500, stops, service_start_min=0, service_end_min=1439)
    routes = [make("1", "9호선"), make("2", "9호선"), make("3", "급행")]
    assert _alt_routes(routes[0], 0, 1, routes, datetime.fromisoformat("2026-12-22T12:00:00+09:00")) == ["급행"]


def test_airport_buses_are_not_recommended():
    at = datetime(2026, 12, 29, 12, 0)
    def route(route_type):
        return BusRoute(id="r", name="6002", fare=3000, stops=(), service_start_min=0, service_end_min=1439,
                        route_type=route_type)
    for airport in ("1", "리무진형 공항버스", "일반형 공항버스", "좌석형 공항버스"):
        assert not route(airport).is_running(at)
    for other in ("3", "15", "공항철도"):
        assert route(other).is_running(at)


def test_ride_time_is_not_shorter_than_the_distance_allows():
    stops = tuple(Stop(str(i), "s", 37.5, lng) for i, lng in enumerate((127.0, 127.005, 127.3)))
    route = BusRoute(id="x", name="M1", fare=2800, stops=stops, avg_stop_minutes=2.0)
    assert route.ride_minutes(0, 1) == 2       # 가까운 정류장은 평균 그대로
    assert route.ride_minutes(0, 2) >= 26      # 약 26km 를 4분에 갈 수는 없다


def test_first_bus_within_the_wait_is_catchable():
    from app.bus.models import catchable
    first, last = 45, 163                                  # 00:45 ~ 02:43
    assert catchable(first, last, 43, wait=11)             # 2분 기다리면 첫차
    assert not catchable(first, last, 20, wait=11)         # 25분은 배차 대기를 넘는다
    assert not catchable(first, last, 170, wait=11)        # 막차 뒤


def test_cheapest_pays_a_little_more_to_save_a_lot_of_time():
    from app.route.search_night_route import _pick_cheapest
    pick = lambda *items: _pick_cheapest(items, lambda i: i[0], lambda i: i[1])
    assert pick((1500, 207), (2800, 58)) == (2800, 58)     # 1,300원 더 내고 149분 단축
    assert pick((1500, 90), (3500, 60)) == (3500, 60)      # 경계: 2,000원, 30분
    assert pick((1500, 90), (3600, 40)) == (1500, 90)      # 2,000원 넘게 비싸다
    assert pick((1500, 80), (2800, 55)) == (1500, 80)      # 30분까지는 빨라지지 않는다


def test_subway_headway_follows_the_time_and_counts_other_destinations():
    from app.route.search_night_route import _headway
    def line(rid, ids, departs):
        stops = tuple(Stop(i, i, 37.5, 127.0, departs=departs) for i in ids)
        return BusRoute(id=rid, name=rid, fare=1550, stops=stops, kind="subway", route_type="2호선")
    noon, night = (720, 732, 744), (1380, 1398, 1416)
    a = line("성수행", ["a", "b", "c"], noon + night)
    b = line("삼성행", ["a", "b", "c", "d"], tuple(t + 6 for t in noon))
    loop = line("반대방향", ["a", "x", "y", "z", "w", "v", "c"], (723, 735))
    assert _headway(a, 0, 2, [a, b, loop], "weekday", 725) == 6     # 두 행선지를 합친다
    assert _headway(a, 0, 2, [a, b, loop], "weekday", 1390) == 18   # 밤에는 밤 간격
    assert _headway(a, 0, 2, [a, b, loop], "weekday", 300) is None


def test_subway_wait_comes_from_the_timetable():
    from app.route.search_night_route import _wait_min
    stop = Stop("a", "a", 37.5, 127.0, departs=(600, 1439))   # 10:00 과 23:59 두 대뿐인 운행 패턴
    route = BusRoute(id="s", name="s", fare=1550, stops=(stop,), kind="subway", interval_min=10)
    at = datetime(2026, 12, 29, 23, 30)
    assert _wait_min(route, stop, at, 2) == 27
    assert _wait_min(route, stop, at.replace(hour=12, minute=0), 2) is None   # 낮에 23:59 열차를 기다리지 않는다
    bus = BusRoute(id="b", name="b", fare=1500, stops=(stop,), interval_min=10)
    assert _wait_min(bus, stop, at, 2) == 5


def test_fake_now_moves_the_search_time(monkeypatch):
    from app.core import config
    from app.route import search_night_route as m
    monkeypatch.setattr(config, "FAKE_NOW", "2027-01-01T23:30")
    assert m._now().strftime("%m-%d %H") == "01-01 23"


def test_subway_pattern_with_one_train_is_recommendable():
    stop = Stop("a", "a", 37.5, 127.0, departs=(1416,))      # 23:36 막차 한 대
    route = BusRoute(id="s", name="s", fare=1550, stops=(stop,), kind="subway", service_start_min=1416, service_end_min=1416)
    assert route.is_running(datetime(2026, 12, 29, 23, 30))


def test_sunday_does_not_fall_back_to_weekday_trains():
    from app.route.search_night_route import _wait_min
    stop = Stop("a", "a", 37.5, 127.0, departs=(1416,), departs_we=(1380,))
    route = BusRoute(id="s", name="s", fare=1550, stops=(stop,), kind="subway")
    assert _wait_min(route, stop, datetime(2027, 1, 3, 23, 30), 0) is None    # 일요일 막차 23:00 뒤
    assert _wait_min(route, stop, datetime(2026, 12, 29, 23, 30), 0) == 6


def test_direction_after_turnaround_is_the_terminus():
    from app.route.search_night_route import _direction
    stops = tuple(Stop(n, n, 37.5, 127.0, direction="회차", is_turn=n == "회차") for n in ("기점", "회차", "중간", "종점"))
    assert [_direction(stops, i) for i in range(3)] == ["회차", "종점", "종점"]
