"""PostgreSQL 연결. DATABASE_URL 이 없으면 DB 없이도 서버가 뜬다(조회 API는 DB 불필요)."""
from collections.abc import AsyncIterator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.core.config import DATABASE_URL


class Base(DeclarativeBase):
    """모든 모델의 부모. 테이블은 기능이 정해질 때 추가한다."""


engine: AsyncEngine | None = (
    create_async_engine(DATABASE_URL, pool_size=5, max_overflow=5, pool_pre_ping=True)
    if DATABASE_URL
    else None
)
_sessionmaker = async_sessionmaker(engine, expire_on_commit=False) if engine else None


async def get_session() -> AsyncIterator[AsyncSession]:
    if _sessionmaker is None:
        raise RuntimeError("DATABASE_URL 이 설정되지 않았습니다")
    async with _sessionmaker() as session:
        yield session


async def ping() -> bool:
    if engine is None:
        return False
    async with engine.connect() as conn:
        await conn.execute(text("SELECT 1"))
    return True


async def prepare_postgis(conn) -> bool:
    """PostgreSQL 이면 PostGIS 확장·geom 컬럼·GiST 인덱스를 준비. 불가능하면 False(반경 검색만 비활성)."""
    if conn.dialect.name != "postgresql":
        return False
    try:
        async with conn.begin_nested():
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS postgis"))
            await conn.execute(text(
                "ALTER TABLE bus_stops ADD COLUMN IF NOT EXISTS geom geography(Point,4326) "
                "GENERATED ALWAYS AS (ST_SetSRID(ST_MakePoint(lng, lat), 4326)::geography) STORED"
            ))
            await conn.execute(text("CREATE INDEX IF NOT EXISTS ix_bus_stops_geom ON bus_stops USING gist (geom)"))
        return True
    except Exception:
        return False
