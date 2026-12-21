from datetime import datetime

from fastapi.testclient import TestClient

from app.main import app
from app.taxi.fare import estimate_fare

from app.bus.provider import SampleBusProvider, get_provider

app.dependency_overrides[get_provider] = lambda: SampleBusProvider()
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
    assert opts[0]["total_fare"] <= opts[-1]["total_fare"]
    assert any(o["kind"] == "bus_taxi" for o in opts)
    assert any(o["kind"] == "taxi" for o in opts)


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


def test_bus_options_get_closer_and_sorted():
    r = client.post("/v1/routes/search", json={**GANGNAM_GURO, "depart_at": "2026-12-18T00:30:00"})
    opts = r.json()["options"]
    fares = [o["total_fare"] for o in opts]
    assert fares == sorted(fares)
    taxi_only = next(o for o in opts if o["kind"] == "taxi")
    # 절약액이 아니라 '목적지에 가까워지는가'가 기준: 버스 후 택시 구간이 택시만 탈 때보다 싸야 한다
    assert all(o["taxi"]["fare"] < taxi_only["total_fare"] for o in opts if o["kind"] == "bus_taxi")


def test_invalid_coordinates_rejected():
    body = {"origin": {"lat": 999, "lng": 0}, "destination": {"lat": 0, "lng": 0}}
    assert client.post("/v1/routes/search", json=body).status_code == 422


def test_같은_정류장에서_내리는_옵션은_하나로_합친다():
    from app.route.schemas import BusLeg, RouteOption, TaxiLeg
    from app.route.search_night_route import merge_same_alight

    def opt(name, alight, fare, minutes):
        taxi = TaxiLeg(from_name=alight, from_lat=0, from_lng=0, distance_m=1000, minutes=3, fare=6700, deeplink="")
        bus = BusLeg(route_name=name, board="a", alight=alight, stops=5, minutes=minutes, fare=2500, wait_minutes=5, walk_m=50)
        return RouteOption(kind="bus_taxi", total_fare=fare, total_minutes=minutes, saved=1000, bus=bus, taxi=taxi)

    out = merge_same_alight([opt("N15", "수유시장", 9200, 60), opt("N16", "수유시장", 9200, 55), opt("N51", "돌곶이역", 13000, 70)])
    assert [o.bus.alight for o in out] == ["수유시장", "돌곶이역"]
    assert out[0].bus.route_name == "N16"          # 같은 요금이면 더 빠른 쪽
    assert out[0].bus.also_routes == ["N15"]


def test_정렬_기준별로_각자의_기준으로_정렬된다():
    base = {**GANGNAM_GURO, "depart_at": "2026-12-18T00:30:00"}
    cheap = client.post("/v1/routes/search", json={**base, "sort": "cheapest"}).json()["options"]
    fast = client.post("/v1/routes/search", json={**base, "sort": "fastest"}).json()["options"]
    assert [o["total_fare"] for o in cheap] == sorted(o["total_fare"] for o in cheap)
    assert [o["total_minutes"] for o in fast] == sorted(o["total_minutes"] for o in fast)
    assert client.post("/v1/routes/search", json={**base, "sort": "weird"}).status_code == 422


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
