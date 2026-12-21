import json

from app.bus.provider import SnapshotBusProvider
from scripts.sync_seoul_night_routes import to_snapshot_route


def test_snapshot_roundtrip(tmp_path):
    route = {"busRouteId": "100100124", "busRouteNm": "N13"}
    stations = [
        {"station": "1", "stationNm": "A", "gpsX": "127.0276", "gpsY": "37.4979", "seq": "1"},
        {"station": "2", "stationNm": "B", "gpsX": "127.0141", "gpsY": "37.4934", "seq": "2"},
    ]
    f = tmp_path / "r.json"
    f.write_text(json.dumps([to_snapshot_route(route, stations)]))
    routes = SnapshotBusProvider(f).night_routes()
    assert routes[0].name == "N13" and routes[0].stops[0].lat == 37.4979
    assert routes[0].stops[1].lng == 127.0141  # gpsX=경도, gpsY=위도


def test_service_window_and_term():
    from datetime import datetime

    from scripts.sync_seoul_night_routes import to_snapshot_route

    info = {"firstBusTm": "20261218234000", "lastBusTm": "20261219041000", "term": "15"}
    r = to_snapshot_route({"busRouteId": "1", "busRouteNm": "N61"}, [], info)
    assert (r["service_start_min"], r["service_end_min"], r["interval_min"]) == (23 * 60 + 40, 4 * 60 + 10, 15)

    from app.bus.models import BusRoute

    b = BusRoute("1", "N61", 2500, (), service_start_min=r["service_start_min"], service_end_min=r["service_end_min"])
    assert b.is_running(datetime(2026, 12, 19, 0, 30)) and not b.is_running(datetime(2026, 12, 19, 4, 30))
    # 자정을 넘기지 않는 구간
    c = BusRoute("2", "X", 2500, (), service_start_min=60, service_end_min=300)
    assert c.is_running(datetime(2026, 1, 1, 2, 0)) and not c.is_running(datetime(2026, 1, 1, 0, 30))


def test_no_ride_through_turnaround():
    from datetime import datetime

    from app.bus.models import BusRoute, Stop
    from app.route.schemas import Place
    from app.route.search_night_route import search_night_route

    # 출발지 근처에서 타서 북쪽으로 가는 노선. 회차(C) 이후 D는 목적지에 훨씬 가깝지만 넘어가면 안 된다.
    stops = (
        Stop("a", "A", 37.50, 127.00, "C방면"),
        Stop("b", "B", 37.55, 127.00, "C방면"),
        Stop("c", "C", 37.60, 127.00, "C방면", True),
        Stop("d", "D", 37.45, 127.10, "A방면"),
    )

    class P:
        def night_routes(self):
            return [BusRoute("1", "T1", 2500, stops, service_start_min=0, service_end_min=1440)]

    r = search_night_route(
        Place(name="o", lat=37.50, lng=127.00), Place(name="x", lat=37.45, lng=127.10),
        datetime(2026, 12, 18, 0, 30), P(),
    )
    for o in r.options:
        if o.bus:
            assert o.bus.alight != "D"


def test_hub_rules():
    from app.bus.hubs import build_index
    from app.bus.models import BusRoute, Stop

    s = lambda i, n: Stop(i, n, 37.5, 127.0)  # noqa: E731
    r1 = BusRoute("1", "N1", 2500, (s("a", "양천공영차고지"), s("b", "강남역3번출구"), s("c", "OO아파트앞"), s("d", "신림사거리"), s("e", "XX센터앞"), s("f", "북인천IC")))
    from app.bus.hubs import MULTI_ROUTE_MIN

    # XX센터앞 은 노선 수가 기준(MULTI_ROUTE_MIN)에 딱 맞게, 이름이 아파트·시설인 곳은 노선이 많아도 제외되는지 본다
    others = [BusRoute(str(n), f"R{n}", 1500, (s("e", "XX센터앞"), s("f", "북인천IC"), s("g", "푸르지오앞"), s("h", "새마을금고"))) for n in range(2, MULTI_ROUTE_MIN + 1)]
    idx = build_index([r1, *others])
    assert "a" not in idx            # 차고지 제외
    assert "b" in idx and "d" in idx # 역·교차로
    assert "c" not in idx            # 일반 정류장
    assert "e" in idx                # 여러 노선이 서는 곳
    assert "f" not in idx            # 여러 노선이 서도 IC는 제외
    assert "g" not in idx and "h" not in idx  # 노선이 많아도 아파트 브랜드·생활 시설 앞은 제외
    assert "e" not in build_index([r1, *others[:-1]])  # 노선 수가 기준에 못 미치면 거점 아님


def test_운행시간이_1시간_미만인_노선은_추천에서_뺀다():
    from datetime import datetime

    from app.bus.models import BusRoute

    # N999고양처럼 서울시 API가 23:10~23:30만 준 경우 (경기 노선, 시간표 불완전)
    bad = BusRoute(id="x", name="N999고양", fare=2500, stops=(),
                   service_start_min=23 * 60 + 10, service_end_min=23 * 60 + 30)
    ok = BusRoute(id="y", name="N61", fare=2500, stops=(),
                  service_start_min=23 * 60 + 40, service_end_min=4 * 60 + 10)
    assert not bad.schedule_reliable and not bad.is_running(datetime(2026, 12, 19, 23, 20))
    assert ok.schedule_reliable and ok.is_running(datetime(2026, 12, 19, 1, 0))
