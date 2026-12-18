from fastapi import APIRouter, HTTPException, Query

from app.db import session as db

from .repo import nearby_stops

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
