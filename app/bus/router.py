from fastapi import APIRouter, HTTPException, Query

from app.core import config
from app.db import session as db

from .arrival import arrival_at
from .provider import get_provider
from .repo import nearby_stops
from .subway_arrival import subway_arrival

router = APIRouter(prefix="/v1/stops", tags=["bus"])


@router.get("/nearby")
async def nearby(
    lat: float = Query(ge=-90, le=90),
    lng: float = Query(ge=-180, le=180),
    radius_m: int = Query(800, ge=50, le=5000),
    limit: int = Query(20, ge=1, le=50),
):
    """반경 내 정류장(거리순)."""
    if db.engine is None:
        raise HTTPException(503, "DB 가 설정되지 않았습니다")
    async for s in db.get_session():
        return await nearby_stops(s, lat, lng, radius_m, limit)


@router.get("/arrival")
def arrival(stop_id: str = Query(min_length=1, max_length=20), route_id: str = Query(min_length=1, max_length=20),
            alight_id: str = Query("", max_length=20)):
    """서울·경기 버스(지하철은 alight_id 도 필요) 한 노선의 지금 도착 정보(초). 앱이 30초마다 불러 카운트다운을 바로잡는다. 못 받으면 live=false."""
    a = _subway(stop_id, route_id, alight_id) if route_id.startswith("S") else arrival_at(stop_id, route_id)
    if a is None:
        return {"live": False, "sec1": None, "sec2": None, "note": ""}
    return {"live": True, "sec1": a.sec1, "sec2": a.sec2, "note": a.note}


def _subway(stop_id: str, route_id: str, alight_id: str):
    if not config.SUBWAY_LIVE:
        return None
    routes = get_provider().night_routes()
    route = next((r for r in routes if r.id == route_id and r.kind == "subway"), None)
    ids = [s.id for s in route.stops] if route else []
    if stop_id not in ids or alight_id not in ids[ids.index(stop_id) + 1:]:
        return None
    i = ids.index(stop_id)
    return subway_arrival(route, i, ids.index(alight_id, i + 1), routes)
