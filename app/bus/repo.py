"""노선·정류장 저장소(DB). 검색 시에는 시작 시 메모리에 올린 데이터를 쓰고, DB 는 원본/편집/반경조회 용도."""

import json
from math import cos, radians

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.geo import haversine_m
from app.db.models import RouteRow, RouteStopRow, StopRow

from .models import BusRoute, Stop, service_window


async def import_routes(session: AsyncSession, raw: list[dict]) -> int:
    """스냅샷 형식(dict 리스트)을 DB 에 반영. 정류장의 is_major_hub/hub_note 덮어쓰기는 보존한다."""
    existing = {s.id: s for s in (await session.scalars(select(StopRow))).all()}
    for r in raw:
        # 요일값(day_windows)을 따로 받아 둔 노선(서울)은 평일 갱신 때 지워지지 않게 이어받는다
        kept = {(seq, sid): json.loads(v) for seq, sid, v in (await session.execute(
            select(RouteStopRow.seq, RouteStopRow.stop_id, RouteStopRow.day_windows)
            .where(RouteStopRow.route_id == r["id"], RouteStopRow.day_windows.is_not(None)))).all()}
        r = {**r, "stops": [s if "day_windows" in s or (i, s["id"]) not in kept else {**s, "day_windows": kept[i, s["id"]]}
                            for i, s in enumerate(r["stops"], start=1)]}
        # 정류소별 막차를 받았다면 노선의 운행창도 거기서 유도한다(노선 API 의 시각은 기점 출발 기준이라 하류 정류소에서 어긋난다)
        times = [(s["first_min"], s["last_min"]) for s in r["stops"] if s.get("first_min") is not None and s.get("last_min") is not None]
        # 노선 운행창은 토·일·공휴일까지 덮어야 한다(그날 실제로 탈 수 있는지는 정류소별 시각으로 거른다)
        times += [tuple(w) for s in r["stops"] for w in s.get("day_windows", {}).values()]
        win = service_window(times)
        await session.merge(RouteRow(
            id=r["id"], name=r["name"], fare=r["fare"],
            interval_min=r.get("interval_min", 30), avg_stop_minutes=r.get("avg_stop_minutes"),
            service_start_min=win[0] if win else r.get("service_start_min", 23 * 60 + 30),
            service_end_min=win[1] if win else r.get("service_end_min", 5 * 60),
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
                first_min=s.get("first_min"), last_min=s.get("last_min"),
                departs=",".join(map(str, s["departs"])) if s.get("departs") else None,
                departs_we=",".join(map(str, s["departs_we"])) if s.get("departs_we") else None,
                day_windows=json.dumps(s["day_windows"]) if s.get("day_windows") else None,
            ))
        await session.flush()
    await session.commit()
    return len(raw)


async def prune_routes(session: AsyncSession, kind: str, keep_ids: set[str], id_prefix: str | None = None) -> dict[str, int]:
    """이번에 받은 목록(keep_ids)에 없는 같은 종류의 노선을 지우고, 어느 노선에도 속하지 않게 된 정류장도 지운다.
    전체를 받았을 때만 호출해야 한다(일부만 받았을 때 호출하면 멀쩡한 노선이 지워진다)."""
    q = select(RouteRow.id).where(RouteRow.kind == kind)
    q = q.where(RouteRow.id.like(f"{id_prefix}%")) if id_prefix else q.where(~RouteRow.id.like("G%"), ~RouteRow.id.like("S%"))  # 접두어가 없으면 서울 버스(경기 G·지하철 S 제외)
    old = set((await session.scalars(q)).all())
    gone = old - keep_ids
    if gone:
        await session.execute(delete(RouteStopRow).where(RouteStopRow.route_id.in_(gone)))
        await session.execute(delete(RouteRow).where(RouteRow.id.in_(gone)))
    used = select(RouteStopRow.stop_id).distinct()
    res = await session.execute(delete(StopRow).where(StopRow.id.not_in(used)))
    await session.commit()
    return {"routes": len(gone), "stops": res.rowcount or 0}


async def recompute_windows(session: AsyncSession) -> int:
    """저장된 정류소별 첫차·막차로 노선의 운행 시작·종료를 다시 계산한다(API 호출 없음)."""
    rows = (await session.execute(
        select(RouteStopRow.route_id, RouteStopRow.first_min, RouteStopRow.last_min)
        .where(RouteStopRow.first_min.is_not(None), RouteStopRow.last_min.is_not(None))
    )).all()
    by: dict[str, list[tuple[int, int]]] = {}
    for rid, f, l in rows:
        by.setdefault(rid, []).append((f, l))
    n = 0
    for rid, times in by.items():
        win = service_window(times)
        if win:
            await session.execute(update(RouteRow).where(RouteRow.id == rid).values(service_start_min=win[0], service_end_min=win[1]))
            n += 1
    await session.commit()
    return n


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
                rs.first_min, rs.last_min,
                tuple(int(x) for x in rs.departs.split(",")) if rs.departs else (),
                tuple(int(x) for x in rs.departs_we.split(",")) if rs.departs_we else (),
                tuple((k, *v) for k, v in json.loads(rs.day_windows).items()) if rs.day_windows else (),
            )
        )
    return [
        BusRoute(
            id=r.id, name=r.name, fare=r.fare, interval_min=r.interval_min,
            service_start_min=r.service_start_min, service_end_min=r.service_end_min,
            kind=r.kind, route_type=r.route_type,
            **({"avg_stop_minutes": r.avg_stop_minutes} if r.avg_stop_minutes else {}),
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
