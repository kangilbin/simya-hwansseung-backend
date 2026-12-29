import asyncio
import sys
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.bus.models import in_window, service_window
from app.bus.repo import import_routes, load_routes, prune_routes
from app.db import models as m
from app.db.session import Base

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from refresh_data import summarize  # noqa: E402


def run(c):
    return asyncio.run(c)


def test_in_window_handles_midnight_wrap():
    assert in_window(5 * 60, 23 * 60 + 46, 12 * 60)
    assert not in_window(5 * 60, 23 * 60 + 46, 23 * 60 + 50)      # 막차 후
    assert in_window(23 * 60 + 40, 4 * 60 + 10, 30)               # 심야: 00:30 은 운행 중
    assert not in_window(23 * 60 + 40, 4 * 60 + 10, 12 * 60)


def test_service_window_from_stop_times():
    # 첫차 05:00~막차 23:46 / 하류 정류소는 05:20~00:10(자정 넘김)
    assert service_window([(300, 1426), (320, 10)]) == (300, 10)
    assert service_window([(629, 700), (239, 122)]) == (239, 122)  # 기준 정류소와 상관없이 가장 이른 첫차~가장 늦은 막차
    assert service_window([]) is None


def _raw(rid, name, kind, last):
    return {"id": rid, "name": name, "fare": 1500, "kind": kind, "stops": [
        {"id": f"{rid}a", "name": "가", "lat": 37.5, "lng": 127.0, "first_min": 300, "last_min": last},
        {"id": "shared", "name": "공용", "lat": 37.51, "lng": 127.0, "first_min": 310, "last_min": last}]}


def test_stop_times_stored_and_prune_removes_only_gone_routes():
    async def go():
        eng = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
        async with eng.begin() as c:
            await c.run_sync(Base.metadata.create_all)
        sm = async_sessionmaker(eng, expire_on_commit=False)
        async with sm() as s:
            await import_routes(s, [_raw("r1", "100", "regular", 1400), _raw("r2", "200", "regular", 1380), _raw("n1", "N1", "night", 240)])
            routes = {r.id: r for r in await load_routes(s)}
            assert routes["r1"].stops[0].last_min == 1400
            assert routes["r1"].service_end_min == 1400  # 운행창이 정류소 시각에서 유도됨
            # r2 가 사라진 새 목록 → r2 와 r2 전용 정류장만 삭제, 공용 정류장·심야는 유지
            gone = await prune_routes(s, "regular", {"r1"})
            assert gone == {"routes": 1, "stops": 1}
            ids = set((await s.scalars(select(m.RouteRow.id))).all())
            assert ids == {"r1", "n1"}
            assert "shared" in set((await s.scalars(select(m.StopRow.id))).all())
        await eng.dispose()
    run(go())


def test_shrink_guard_and_summary():
    old = {"routes": {f"r{i}": (f"{i}", 2) for i in range(100)}, "stops": 200}
    ok = {f"r{i}": _raw(f"r{i}", str(i), "regular", 1400) for i in range(95)}
    lines, warns = summarize(old, ok)
    assert not [w for w in warns if "노선이" in w]
    bad = {f"r{i}": _raw(f"r{i}", str(i), "regular", 1400) for i in range(50)}
    _, warns = summarize(old, bad)
    assert any("노선이" in w for w in warns)


def test_갱신_계획은_새것_바뀐것_오래된것만_고른다():
    from datetime import datetime, timedelta
    from incremental import make_plan
    now = datetime(2026, 12, 21)
    old_at = (now - timedelta(days=40)).isoformat()
    new_at = (now - timedelta(days=3)).isoformat()
    targets = {"a": "s1", "b": "s2x", "c": "s3", "d": "s4", "e": "s5"}   # e 는 새 노선
    state = {"a": {"sig": "s1", "at": new_at}, "b": {"sig": "s2", "at": new_at},
             "c": {"sig": "s3", "at": old_at}, "d": {"sig": "s4", "at": new_at}}
    plan = make_plan(targets, state, set(), now, budget=5, max_age_days=30)
    assert plan == [("e", "new"), ("b", "changed"), ("c", "stale")]       # a·d 는 그대로 둔다(호출 없음)
    assert make_plan(targets, state, set(), now, budget=0, max_age_days=30) == [("e", "new"), ("b", "changed")]


def test_상태가_없어도_DB에_있는_노선은_다시_받지_않는다():
    from datetime import datetime
    from incremental import make_plan
    plan = make_plan({"a": "x", "b": "y"}, {}, {"a"}, datetime(2026, 12, 21))
    assert plan == [("b", "new")]


def test_한도_초과로_XML이_와도_받은_노선은_남긴다(monkeypatch):
    import httpx
    import refresh_data
    monkeypatch.setattr(refresh_data.time, "sleep", lambda s: None)
    calls = []

    def reply(request):
        calls.append(request)
        if len(calls) > 3:
            return httpx.Response(200, text="<OpenAPI_ServiceResponse>LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS_ERROR</OpenAPI_ServiceResponse>")
        return httpx.Response(200, json={"msgHeader": {"headerCd": "0"}, "msgBody": {"itemList": []}})

    todo = [({"busRouteId": str(i), "busRouteNm": str(i), "routeType": "3"}, "regular") for i in range(9)]
    with httpx.Client(transport=httpx.MockTransport(reply)) as c:
        routes, finished = refresh_data.fetch_routes(c, todo)
    assert list(routes) == ["0"] and not finished and len(calls) == 6   # 연속 3번 실패하면 멈춘다
