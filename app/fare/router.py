import time
from collections import defaultdict, deque

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import session as db
from app.db.models import FareReport

from .schemas import FareReportIn

router = APIRouter(prefix="/v1", tags=["fare"])

# 익명 제보라 남용을 막는다: IP당 1시간에 10건(단일 프로세스 메모리 기준. 서버를 늘리면 외부 저장소 필요)
LIMIT, WINDOW = 10, 3600
_hits: dict[str, deque[float]] = defaultdict(deque)


def _allow(ip: str) -> bool:
    now = time.monotonic()
    q = _hits[ip]
    while q and now - q[0] > WINDOW:
        q.popleft()
    if len(q) >= LIMIT:
        return False
    q.append(now)
    return True


async def session_dep():
    if db.engine is None:
        raise HTTPException(503, "DB 가 설정되지 않았습니다")
    async for s in db.get_session():
        yield s


@router.post("/fare-reports", status_code=201)
async def report_fare(body: FareReportIn, request: Request, session: AsyncSession = Depends(session_dep)):
    ip = request.client.host if request.client else "unknown"
    if not _allow(ip):
        raise HTTPException(429, "잠시 후 다시 시도해 주세요")
    r = lambda v: round(v, 3)  # noqa: E731  ≈100m 단위로 뭉갠다
    session.add(FareReport(
        origin_lat=r(body.origin_lat), origin_lng=r(body.origin_lng),
        dest_lat=r(body.dest_lat), dest_lng=r(body.dest_lng),
        estimated_fare=body.estimated_fare, actual_fare=body.actual_fare, taken_at=body.taken_at,
    ))
    await session.commit()
    return {"ok": True}
