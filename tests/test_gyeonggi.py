import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from refresh_gyeonggi import build_routes, parse  # noqa: E402

ROUTE = ("routeId|routeName|routeTypeCd|endStationName|turnSeq|upFirstTime|upLastTime|downFirstTime|downLastTime|peekAlloc^"
         "1|10|13|끝|2|05:00|23:50|06:00|23:00|12^2|시외|43|끝|1|05:00|23:00|05:00|23:00|10^3|시각없음|30|끝|1|||||")
STATIONS = ("routeId|staOrder|stationId|stationName|x|y^"
            "1|2|12|둘|127.1|37.2^1|1|11|하나|127.0|37.1^1|3|13|셋|127.2|37.3^2|1|11|하나|127.0|37.1^3|1|11|하나|127.0|37.1")


def test_파일에서_노선을_만든다():
    routes = build_routes(parse(ROUTE.encode()), parse(STATIONS.encode("cp949")))
    assert list(routes) == ["G1"]                       # 시외버스와 시각 없는 노선은 뺀다
    r = routes["G1"]
    assert (r["name"], r["fare"], r["interval_min"], r["route_type"]) == ("10", 1500, 12, "일반형시내버스")
    assert [s["id"] for s in r["stops"]] == ["G11", "G12", "G13"]
    assert [s["is_turn"] for s in r["stops"]] == [False, True, False]
    # 회차 전은 상행 막차 + 순번×2.2분(자정 넘김), 회차 뒤는 하행 기준
    assert [s["last_min"] for s in r["stops"]] == [23 * 60 + 50, 23 * 60 + 52, 23 * 60]


def test_토일공휴일_첫막차도_정류장별로_만든다():
    route = ("routeId|routeName|routeTypeCd|turnSeq|upFirstTime|upLastTime|downFirstTime|downLastTime|"
             "satUpFirstTime|satUpLastTime|weUpFirstTime|weUpLastTime^1|10|13|2|05:00|23:50|06:00|23:00|05:30|23:00||")
    stops = build_routes(parse(route.encode()), parse(STATIONS.encode()))["G1"]["stops"]
    assert stops[1]["day_windows"] == {"sat": [5 * 60 + 32, 23 * 60 + 2]}   # 순번×2.2분, 빈 요일은 넣지 않는다
    assert stops[2]["day_windows"] == {}                                    # 값이 없는 방향은 평일 값을 쓴다
