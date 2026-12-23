"""지하철 실시간 도착: 2026-12-23 서울역 실제 응답(fixtures/subway_arrival_seoul.json)으로 확인."""
import json
from datetime import datetime
from pathlib import Path

import pytest

from app.bus import subway_arrival as m
from app.bus.models import BusRoute, Stop
from app.core.usage import DailyCounter

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "subway_arrival_seoul.json").read_text())
NOW = datetime(2026, 12, 23, 8, 49, 30, tzinfo=m.KST)


def _route(line, *names):
    return BusRoute("S" + "".join(names), f"{line} {names[-1][:-1]}행", 1550,
                    tuple(Stop(f"S-{n}", n, 37.5, 127.0) for n in names), kind="subway")


@pytest.fixture
def calls(monkeypatch, tmp_path):
    seen = []

    class R:
        def raise_for_status(self): pass
        def json(self): return FIXTURE

    monkeypatch.setattr(m.httpx, "get", lambda url, **k: seen.append(url) or R())
    monkeypatch.setattr(m.config, "SEOUL_OPENAPI_KEY", "k")
    monkeypatch.setattr(m, "_counter", DailyCounter(tmp_path / "u.json", 2))
    m._cache.clear()
    m._failed.clear()
    return seen


def test_direction_destination_and_age(calls):
    r = _route("4호선", "서울역", "회현역", "불암산역")
    # 상행(회현 방면) 불암산행 120초·330초, 생성 후 15초 지남
    a = m.subway_arrival(r, 0, 1, [r], NOW)
    assert (a.sec1, a.sec2) == (105, 315)
    # 같은 역은 캐시를 쓴다
    m.subway_arrival(r, 0, 1, [r], NOW)
    assert len(calls) == 1


def test_message_when_no_seconds(calls):
    r = _route("1호선", "서울역", "시청역", "청량리역")
    a = m.subway_arrival(r, 0, 1, [r], NOW)
    assert a.sec1 is None and a.note


def test_train_that_stops_short_is_excluded(calls):
    r = _route("4호선", "서울역", "회현역", "당고개역")   # 불암산행은 이 노선 정보만으로는 당고개까지 간다고 볼 수 없다
    assert m.subway_arrival(r, 0, 2, [r], NOW) is None


def test_stale_unsupported_and_daily_limit(calls):
    r = _route("4호선", "서울역", "회현역", "불암산역")
    assert m.subway_arrival(r, 0, 1, [r], NOW.replace(hour=9)) is None          # 오래된 정보
    assert m.subway_arrival(_route("신림선", "가역", "나역"), 0, 1, [], NOW) is None   # 미지원 노선은 부르지 않는다
    for name in ("가", "나", "다"):
        m._rows(name)
    assert len(calls) == 2   # 일 상한 2


def test_polling_endpoint_for_subway(monkeypatch):
    from fastapi.testclient import TestClient

    from app.bus import router
    from app.bus.arrival import Arrival
    from app.bus.provider import StaticBusProvider
    from app.main import app

    r = _route("4호선", "서울역", "회현역", "불암산역")
    monkeypatch.setattr(router, "get_provider", lambda: StaticBusProvider([r]))
    monkeypatch.setattr(router, "subway_arrival", lambda route, i, j, routes: Arrival(100, None, "") if (i, j) == (0, 2) else None)
    monkeypatch.setattr(router.config, "SUBWAY_LIVE", True)
    c = TestClient(app)
    q = {"stop_id": "S-서울역", "route_id": r.id, "alight_id": "S-불암산역"}
    assert c.get("/v1/stops/arrival", params=q).json() == {"live": True, "sec1": 100, "sec2": None, "note": ""}
    assert c.get("/v1/stops/arrival", params={**q, "alight_id": ""}).json()["live"] is False
