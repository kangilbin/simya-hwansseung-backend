"""노선·정류장 저장소(DB). 검색 시에는 시작 시 메모리에 올린 데이터를 쓰고, DB 는 원본/편집/반경조회 용도."""
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import RouteRow, RouteStopRow, StopRow

from .models import BusRoute, Stop


async def import_routes(session: AsyncSession, raw: list[dict]) -> int:
    """스냅샷 형식(dict 리스트)을 DB 에 반영. 정류장의 is_major_hub/hub_note 덮어쓰기는 보존한다."""
    existing = {s.id: s for s in (await session.scalars(select(StopRow))).all()}
    for r in raw:
        await session.merge(RouteRow(
            id=r["id"], name=r["name"], fare=r["fare"],
            interval_min=r.get("interval_min", 30),
            service_start_min=r.get("service_start_min", 23 * 60 + 30),
            service_end_min=r.get("service_end_min", 5 * 60),
        ))
        await session.execute(delete(RouteStopRow).where(RouteStopRow.route_id == r["id"]))
        for s in r["stops"]:
            row = existing.get(s["id"])
            if row is not None:
                row.name, row.lat, row.lng = s["name"], s["lat"], s["lng"]
            else:
                row = StopRow(id=s["id"], name=s["name"], lat=s["lat"], lng=s["lng"])
                session.add(row)
                existing[s["id"]] = row
        await session.flush()  # 정류장을 먼저 저장해야 노선-정류장 외래키가 성립한다
        for seq, s in enumerate(r["stops"], start=1):
            session.add(RouteStopRow(
                route_id=r["id"], seq=seq, stop_id=s["id"],
                direction=s.get("direction", ""), is_turn=bool(s.get("is_turn", False)),
            ))
        await session.flush()
    await session.commit()
    return len(raw)


async def load_routes(session: AsyncSession) -> list[BusRoute]:
    routes = (await session.scalars(select(RouteRow).order_by(RouteRow.id))).all()
    rows = (await session.execute(
        select(RouteStopRow, StopRow).join(StopRow, StopRow.id == RouteStopRow.stop_id)
        .order_by(RouteStopRow.route_id, RouteStopRow.seq)
    )).all()
    by_route: dict[str, list[Stop]] = {}
    for rs, st in rows:
        if "(가상)" in st.name:  # 실제로 서지 않는 가상 정류장 제외
            continue
        by_route.setdefault(rs.route_id, []).append(
            Stop(
                st.id, st.name, st.lat, st.lng, rs.direction, rs.is_turn,
                st.is_major_hub, st.hub_note, st.auto_hub, st.auto_note,
            )
        )
    return [
        BusRoute(
            id=r.id, name=r.name, fare=r.fare, interval_min=r.interval_min,
            service_start_min=r.service_start_min, service_end_min=r.service_end_min,
            stops=tuple(by_route.get(r.id, [])),
        )
        for r in routes
    ]


async def nearby_stops(session: AsyncSession, lat: float, lng: float, radius_m: int, limit: int = 20) -> list[dict]:
    """PostGIS 반경 검색(GiST 인덱스). PostGIS 가 없으면 예외."""
    res = await session.execute(
        text(
            "SELECT id, name, lat, lng, ST_Distance(geom, p.g) AS dist FROM bus_stops, "
            "(SELECT ST_SetSRID(ST_MakePoint(:lng, :lat), 4326)::geography AS g) p "
            "WHERE ST_DWithin(geom, p.g, :r) ORDER BY dist LIMIT :n"
        ),
        {"lat": lat, "lng": lng, "r": radius_m, "n": limit},
    )
    return [dict(id=r.id, name=r.name, lat=r.lat, lng=r.lng, distance_m=round(r.dist)) for r in res]
