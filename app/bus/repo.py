"""노선·정류장 저장소(DB). 검색 시에는 시작 시 메모리에 올린 데이터를 쓰고, DB 는 원본/편집/반경조회 용도."""
from math import cos, radians

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.geo import haversine_m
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
            kind=r.get("kind", "night"), route_type=r.get("route_type", ""),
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
            kind=r.kind, route_type=r.route_type,
            stops=tuple(by_route.get(r.id, [])),
        )
        for r in routes
    ]


async def nearby_stops(session: AsyncSession, lat: float, lng: float, radius_m: int, limit: int = 20) -> list[dict]:
    """반경 내 정류장. 위경도 범위로 먼저 거른 뒤 거리를 계산한다(SQLite/PostgreSQL 공통, 확장 불필요).
    정류장이 수만 개를 넘어 공간 질의가 무거워지면 PostGIS 로 교체한다."""
    dlat = radius_m / 111_000
    dlng = radius_m / (111_000 * max(cos(radians(lat)), 0.01))
    rows = (await session.execute(
        select(StopRow.id, StopRow.name, StopRow.lat, StopRow.lng).where(
            StopRow.lat.between(lat - dlat, lat + dlat), StopRow.lng.between(lng - dlng, lng + dlng)
        )
    )).all()
    hits = [(haversine_m(lat, lng, r.lat, r.lng), r) for r in rows]
    hits = sorted((h for h in hits if h[0] <= radius_m), key=lambda h: h[0])[:limit]
    return [dict(id=r.id, name=r.name, lat=r.lat, lng=r.lng, distance_m=round(d)) for d, r in hits]
