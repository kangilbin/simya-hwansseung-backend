from fastapi import APIRouter, HTTPException, Query, Request

from app.db import session as db

from .repo import nearby_stops

router = APIRouter(prefix="/v1/stops", tags=["bus"])


@router.get("/nearby")
async def nearby(
    request: Request,
    lat: float = Query(ge=-90, le=90),
    lng: float = Query(ge=-180, le=180),
    radius_m: int = Query(800, ge=50, le=5000),
    limit: int = Query(20, ge=1, le=50),
):
    """반경 내 정류장(PostGIS). DB/PostGIS 가 없으면 501."""
    if db.engine is None or not getattr(request.app.state, "postgis", False):
        raise HTTPException(501, "PostGIS 가 준비되지 않았습니다")
    async for s in db.get_session():
        return await nearby_stops(s, lat, lng, radius_m, limit)
