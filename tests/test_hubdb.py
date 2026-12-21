import asyncio
import copy

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.bus.hubs import build_index
from app.bus.models import BusRoute, Stop
from app.bus.repo import import_routes, load_routes
from app.db import models as m
from app.db.session import Base

RAW = [{
    "id": "R1", "name": "N1", "fare": 2500, "interval_min": 20,
    "service_start_min": 1380, "service_end_min": 240,
    "stops": [
        {"id": "s1", "name": "강남역", "lat": 37.5, "lng": 127.0, "direction": "A방면", "is_turn": False},
        {"id": "s2", "name": "OO아파트앞", "lat": 37.51, "lng": 127.0, "direction": "A방면", "is_turn": False},
        {"id": "s3", "name": "XX정류장", "lat": 37.52, "lng": 127.0, "direction": "A방면", "is_turn": True},
    ],
}]


def run(coro):
    return asyncio.run(coro)


async def _db():
    eng = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    async with eng.begin() as c:
        await c.run_sync(Base.metadata.create_all)
    return eng, async_sessionmaker(eng, expire_on_commit=False)


def test_import_load_roundtrip_and_overrides_survive_resync():
    async def go():
        eng, sm = await _db()
        async with sm() as s:
            assert await import_routes(s, RAW) == 1
            routes = await load_routes(s)
            assert routes[0].name == "N1" and [x.id for x in routes[0].stops] == ["s1", "s2", "s3"]
            assert routes[0].stops[2].is_turn and routes[0].interval_min == 20
            # 사람이 지정 + 자동 태깅
            await s.execute(update(m.StopRow).where(m.StopRow.id == "s3").values(is_major_hub=True, hub_note="대로변"))
            await s.execute(update(m.StopRow).where(m.StopRow.id == "s1").values(auto_hub=True, auto_note="자동"))
            await s.commit()
            # 재동기화(좌표가 바뀌어도) → 지정값·자동값은 유지
            changed = copy.deepcopy(RAW)
            changed[0]["stops"][2]["lat"] = 37.53
            await import_routes(s, changed)
            s3 = await s.scalar(select(m.StopRow).where(m.StopRow.id == "s3"))
            s1 = await s.scalar(select(m.StopRow).where(m.StopRow.id == "s1"))
            assert s3.is_major_hub is True and s3.hub_note == "대로변" and s3.lat == 37.53
            assert s1.auto_hub is True
            assert (await s.scalar(select(m.RouteStopRow.seq).where(m.RouteStopRow.stop_id == "s3"))) == 3
        await eng.dispose()

    run(go())


def _route(*stops):
    return BusRoute("r", "N1", 2500, tuple(stops))


def test_manual_beats_auto_beats_name_rules():
    s = lambda i, n, **kw: Stop(i, n, 37.5, 127.0, **kw)  # noqa: E731
    idx = build_index([_route(
        s("a", "강남역", hub=False),                       # 사람이 제외 → 이름이 역이어도 제외
        s("b", "OO정류장", hub=True, hub_note="새벽 택시 많음"),  # 사람이 거점 → 이름 규칙 무관
        s("c", "강남역앞", auto_hub=False),                # 자동 제외 → 이름 규칙보다 우선
        s("d", "OO정류장2", auto_hub=True, auto_note="역세권"),
        s("e", "차고지", auto_hub=True, auto_note="x", hub=False),  # 사람 제외가 자동 거점보다 우선
        s("f", "신림사거리"),                              # 태깅 전 → 이름 규칙
    )])
    assert "a" not in idx and idx["b"] == "새벽 택시 많음"
    assert "c" not in idx and idx["d"] == "역세권"
    assert "e" not in idx and "f" in idx


def test_nearby_stops_bbox_and_distance():
    from app.bus.repo import nearby_stops

    async def go():
        eng, sm = await _db()
        async with sm() as s:
            await import_routes(s, RAW)
            near = await nearby_stops(s, 37.5, 127.0, 300)
            assert [h["id"] for h in near] == ["s1"] and near[0]["distance_m"] == 0
            wide = await nearby_stops(s, 37.5, 127.0, 3000)
            assert [h["id"] for h in wide] == ["s1", "s2", "s3"]
            assert wide[0]["distance_m"] <= wide[1]["distance_m"] <= wide[2]["distance_m"]
            assert await nearby_stops(s, 36.0, 127.0, 3000) == []
        await eng.dispose()

    run(go())


def test_역_근처여도_아파트_앞은_거점이_아니다():
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import tag_hubs

    st = [(37.5, 127.0)]  # 정류장 바로 옆에 역이 있다고 가정
    f = lambda n: tag_hubs.classify(n, 37.5, 127.0, 1, st, 300, 3)[0]
    assert f("잠실엘스아파트앞") is False
    assert f("지축역센트럴푸르지오아파트") is False
    assert f("홍대입구") is True            # 진짜 역 입구는 그대로 거점
    assert f("개봉역.영화아파트") is True    # 이름에 역이 직접 들어가면 예외


def test_서지_않는_정류장과_도로시설에는_내리지_않는다():
    from app.bus.hubs import alight_note
    ok = Stop(id="a", name="사당역", lat=0, lng=0)
    assert alight_note(ok, {"a": "역 앞"}) == "역 앞"
    for name in ("법곳IC(미정차)", "판교TG(미정차)", "일산터널앞", "용인차고지"):
        bad = Stop(id="b", name=name, lat=0, lng=0)
        assert alight_note(bad, {"b": "거점으로 잘못 분류됨"}) is None  # 거점이어도 제외
