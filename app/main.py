import asyncio
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app import batch
from app.bus.provider import StaticBusProvider, set_provider
from app.bus.repo import load_routes
from app.db import models as _models  # noqa: F401  (테이블 등록)
from app.db import session as db
from app.admin import router as admin_router
from app.bus.router import router as bus_router
from app.place.router import router as place_router
from app.route.router import router as route_router

@asynccontextmanager
async def lifespan(app: FastAPI):
    async with httpx.AsyncClient() as client:
        app.state.http = client
        if db.engine is not None:
            await db.init_schema()  # 테이블 생성 + 빠진 컬럼 보정
            async for s in db.get_session():  # 노선·정류장을 메모리에 올려 검색은 DB 조회 없이 처리
                routes = await load_routes(s)
                if routes:
                    set_provider(StaticBusProvider(routes))
        monthly = batch.start()
        yield
        await asyncio.to_thread(batch.stop, monthly)
    if db.engine is not None:
        await db.engine.dispose()


app = FastAPI(title="심야환승 API", version="0.1.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
app.include_router(route_router)
app.include_router(place_router)
app.include_router(bus_router)
app.include_router(admin_router)


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/health/db")
async def health_db():
    """DB 연결 확인. 미설정이면 configured=false, 연결 실패면 ok=false."""
    if db.engine is None:
        return {"configured": False, "ok": False}
    try:
        return {"configured": True, "ok": await db.ping()}
    except Exception as e:  # 접속 정보는 노출하지 않는다
        return {"configured": True, "ok": False, "error": type(e).__name__}
