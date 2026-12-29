import asyncio
import json
import sys
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.bus.repo import import_routes
from app.db.models import Base

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from refresh_seoul_weekend import differs, match_times, save_day  # noqa: E402


def route(first: int, last: int) -> dict:
    stop = lambda i, n: {"id": i, "name": n, "lat": 37.5, "lng": 127.0, "first_min": first, "last_min": last}  # noqa: E731
    return {"id": "100", "name": "1", "fare": 1500, "stops": [stop("a", "하나"), stop("b", "둘")]}


def load(path: Path, raw: dict) -> None:
    async def run():
        engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(engine)() as s:
            await import_routes(s, [raw])
        await engine.dispose()
    asyncio.run(run())


def test_주말값은_따로_저장되고_평일_갱신에도_남는다(tmp_path):
    path = tmp_path / "t.db"
    load(path, route(300, 1380))
    con = create_engine(f"sqlite:///{path}").connect()
    matched = match_times(con, "100", {1: (360, 1410, "하나"), 2: (360, 1410, "다른 이름")})
    assert matched == [(1, 300, 1380, 360, 1410)]      # 이름이 다른 순번은 쓰지 않는다
    save_day(con, "100", "sat", matched)
    con.commit()
    query = text("select first_min, last_min, day_windows from bus_route_stops order by seq")
    assert con.execute(query).fetchall()[0][:2] == (300, 1380)   # 평일 값은 그대로
    assert con.execute(text("select service_end_min from bus_routes")).fetchone()[0] == 1410
    con.close()

    load(path, route(310, 1370))                        # 평일 갱신
    con = create_engine(f"sqlite:///{path}").connect()
    first, last, days = con.execute(query).fetchall()[0]
    assert (first, last, json.loads(days)) == (310, 1370, {"sat": [360, 1410]})
    con.close()


def test_몇_분_흔들림은_같은_값으로_본다():
    assert not differs(1411, 1412)
    assert not differs(1439, 2)      # 자정을 사이에 둔 3분 차이
    assert differs(1380, 1350)
    assert differs(None, 300)
