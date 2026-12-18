import logging

from fastapi import APIRouter, Depends, Header
from sqlalchemy import select

from app.bus.provider import BusProvider, get_provider
from app.db import session as db
from app.db.models import Device
from app.me.auth import _bearer, hash_token
from app.me.router import record_search

from .schemas import SearchRequest, SearchResponse
from .search_night_route import search_night_route

router = APIRouter(prefix="/v1/routes", tags=["route"])
log = logging.getLogger(__name__)


@router.post("/search", response_model=SearchResponse)
async def search(
    req: SearchRequest,
    authorization: str | None = Header(default=None),
    provider: BusProvider = Depends(get_provider),
):
    result = search_night_route(req.origin, req.destination, req.depart_at, provider)
    token = _bearer(authorization)
    if token and db.engine is not None:  # 기기 토큰이 있을 때만 기록. 실패해도 검색 결과는 반환
        try:
            async for s in db.get_session():
                dev = await s.scalar(select(Device).where(Device.token_hash == hash_token(token)))
                if dev:
                    best = max((o.saved for o in result.options), default=0)
                    await record_search(s, dev.id, req.origin, req.destination, best)
        except Exception:
            log.exception("검색 기록 저장 실패")
    return result
