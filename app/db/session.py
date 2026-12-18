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
