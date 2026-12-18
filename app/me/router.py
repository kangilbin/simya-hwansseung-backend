from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Device, FareReport, Favorite, SearchHistory

from .auth import current_device, hash_token, new_token, session_dep
from .schemas import FareReportIn, FavoriteIn, FavoriteOut, HistoryOut, TokenOut

router = APIRouter(prefix="/v1", tags=["me"])
MAX_PLACE_FAVORITES = 20
HISTORY_KEEP = 50


@router.post("/devices", response_model=TokenOut, status_code=201)
async def register_device(session: AsyncSession = Depends(session_dep)):
    token = new_token()
    session.add(Device(token_hash=hash_token(token)))
    await session.commit()
    return TokenOut(token=token)


@router.delete("/me", status_code=204)
async def delete_my_data(device: Device = Depends(current_device), session: AsyncSession = Depends(session_dep)):
    """기기와 연결된 모든 데이터(즐겨찾기·기록·제보)를 삭제."""
    await session.delete(device)
    await session.commit()
    return Response(status_code=204)


# ---- 즐겨찾기 ----
@router.get("/me/favorites", response_model=list[FavoriteOut])
async def list_favorites(device: Device = Depends(current_device), session: AsyncSession = Depends(session_dep)):
    rows = await session.scalars(select(Favorite).where(Favorite.device_id == device.id).order_by(Favorite.id))
    return [FavoriteOut(id=r.id, kind=r.kind, name=r.name, lat=r.lat, lng=r.lng) for r in rows]


@router.put("/me/favorites", response_model=FavoriteOut)
async def put_favorite(body: FavoriteIn, device: Device = Depends(current_device), session: AsyncSession = Depends(session_dep)):
    """home/work 는 덮어쓰기, place 는 추가(최대 20개)."""
    if body.kind in ("home", "work"):
        fav = await session.scalar(select(Favorite).where(Favorite.device_id == device.id, Favorite.kind == body.kind))
        if fav:
            fav.name, fav.lat, fav.lng = body.name, body.lat, body.lng
        else:
            fav = Favorite(device_id=device.id, **body.model_dump())
            session.add(fav)
    else:
        n = await session.scalar(select(func.count()).select_from(Favorite).where(Favorite.device_id == device.id, Favorite.kind == "place"))
        if (n or 0) >= MAX_PLACE_FAVORITES:
            raise HTTPException(409, f"즐겨찾기는 최대 {MAX_PLACE_FAVORITES}개까지 저장할 수 있어요")
        fav = Favorite(device_id=device.id, **body.model_dump())
        session.add(fav)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(409, "이미 저장된 즐겨찾기입니다")
    return FavoriteOut(id=fav.id, kind=fav.kind, name=fav.name, lat=fav.lat, lng=fav.lng)


@router.delete("/me/favorites/{fav_id}", status_code=204)
async def delete_favorite(fav_id: int, device: Device = Depends(current_device), session: AsyncSession = Depends(session_dep)):
    res = await session.execute(delete(Favorite).where(Favorite.id == fav_id, Favorite.device_id == device.id))
    await session.commit()
    if res.rowcount == 0:
        raise HTTPException(404, "없는 즐겨찾기입니다")
    return Response(status_code=204)


# ---- 검색 기록 ----
@router.get("/me/history", response_model=list[HistoryOut])
async def list_history(device: Device = Depends(current_device), session: AsyncSession = Depends(session_dep)):
    rows = await session.scalars(
        select(SearchHistory).where(SearchHistory.device_id == device.id).order_by(SearchHistory.id.desc()).limit(20)
    )
    return list(rows)


@router.delete("/me/history", status_code=204)
async def clear_history(device: Device = Depends(current_device), session: AsyncSession = Depends(session_dep)):
    await session.execute(delete(SearchHistory).where(SearchHistory.device_id == device.id))
    await session.commit()
    return Response(status_code=204)


# ---- 요금 제보 ----
@router.post("/me/fare-reports", status_code=201)
async def report_fare(body: FareReportIn, device: Device = Depends(current_device), session: AsyncSession = Depends(session_dep)):
    r = lambda v: round(v, 3)  # noqa: E731  ≈100m 단위로 뭉갠다
    session.add(FareReport(
        device_id=device.id,
        origin_lat=r(body.origin_lat), origin_lng=r(body.origin_lng),
        dest_lat=r(body.dest_lat), dest_lng=r(body.dest_lng),
        estimated_fare=body.estimated_fare, actual_fare=body.actual_fare, taken_at=body.taken_at,
    ))
    await session.commit()
    return {"ok": True}


async def record_search(session: AsyncSession, device_id, origin, dest, best_saved: int | None) -> None:
    """검색 기록 저장 + 최근 50개만 유지. 실패해도 검색 응답에는 영향 없음(호출부에서 처리)."""
    session.add(SearchHistory(
        device_id=device_id,
        origin_name=origin.name or "출발지", origin_lat=origin.lat, origin_lng=origin.lng,
        dest_name=dest.name or "도착지", dest_lat=dest.lat, dest_lng=dest.lng,
        best_saved=best_saved,
    ))
    await session.flush()
    old = (await session.scalars(
        select(SearchHistory.id).where(SearchHistory.device_id == device_id)
        .order_by(SearchHistory.id.desc()).offset(HISTORY_KEEP)
    )).all()
    if old:
        await session.execute(delete(SearchHistory).where(SearchHistory.id.in_(old)))
    await session.commit()
