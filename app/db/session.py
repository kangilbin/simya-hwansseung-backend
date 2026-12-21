"""PostgreSQL 연결. DATABASE_URL 이 없으면 DB 없이도 서버가 뜬다(조회 API는 DB 불필요)."""
from collections.abc import AsyncIterator

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.core.config import DATABASE_URL


class Base(DeclarativeBase):
    """모든 모델의 부모. 테이블은 기능이 정해질 때 추가한다."""


def _make_engine() -> AsyncEngine | None:
    if not DATABASE_URL:
        return None
    if DATABASE_URL.startswith("sqlite"):
        eng = create_async_engine(DATABASE_URL)

        @event.listens_for(eng.sync_engine, "connect")
        def _pragmas(dbapi, _):  # 서버가 읽는 중에도 sync 스크립트가 쓸 수 있게 WAL, 외래키 검사 켜기
            cur = dbapi.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()

        return eng
    return create_async_engine(DATABASE_URL, pool_size=5, max_overflow=5, pool_pre_ping=True)


engine: AsyncEngine | None = _make_engine()
_sessionmaker = async_sessionmaker(engine, expire_on_commit=False) if engine else None


async def get_session() -> AsyncIterator[AsyncSession]:
    if _sessionmaker is None:
        raise RuntimeError("DATABASE_URL 이 설정되지 않았습니다")
    async with _sessionmaker() as session:
        yield session


async def init_schema() -> None:
    """테이블을 만들고, 기존 SQLite DB 에 없는 컬럼(NULL 허용)은 추가한다. 스키마가 바뀌어도 DB 를 지우고 다시 받지 않아도 된다."""
    if engine is None:
        return
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        if engine.dialect.name != "sqlite":
            return  # PostgreSQL 은 마이그레이션 도구(Alembic)로 관리한다

        def add_missing(sync_conn):
            for table in Base.metadata.sorted_tables:
                have = {r[1] for r in sync_conn.exec_driver_sql(f"PRAGMA table_info({table.name})")}
                for col in table.columns:
                    if col.name in have:
                        continue
                    if not col.nullable and col.server_default is None:
                        raise RuntimeError(f"{table.name}.{col.name}: NULL 불가 컬럼은 자동 추가할 수 없습니다(수동 마이그레이션 필요)")
                    sync_conn.exec_driver_sql(f"ALTER TABLE {table.name} ADD COLUMN {col.name} {col.type.compile(sync_conn.dialect)}")

        await conn.run_sync(add_missing)


async def ping() -> bool:
    if engine is None:
        return False
    async with engine.connect() as conn:
        await conn.execute(text("SELECT 1"))
    return True
