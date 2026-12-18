from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.db import models as _models  # noqa: F401  (테이블 등록)
from app.db import session as db
from app.fare.router import router as fare_router
from app.place.router import router as place_router
from app.route.router import router as route_router

@asynccontextmanager
async def lifespan(app: FastAPI):
    async with httpx.AsyncClient() as client:
        app.state.http = client
        if db.engine is not None:
            async with db.engine.begin() as conn:
                await conn.run_sync(db.Base.metadata.create_all)  # 개발용. 운영은 Alembic 마이그레이션
        yield
    if db.engine is not None:
        await db.engine.dispose()


app = FastAPI(title="심야환승 API", version="0.1.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
app.include_router(route_router)
app.include_router(place_router)
app.include_router(fare_router)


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
