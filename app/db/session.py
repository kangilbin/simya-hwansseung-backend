"""DB 연결. 운영은 MariaDB(DATABASE_URL), 테스트와 미설정 시에는 SQLite."""
from collections.abc import AsyncIterator

from sqlalchemy import event, inspect, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.core.config import DATABASE_URL


class Base(DeclarativeBase):
    """모든 모델의 부모."""

    # DB 기본 문자셋이 무엇이든 한글이 깨지지 않게 하고, 문자열 비교를 SQLite 와 같게(대소문자·끝 공백 구분) 맞춘다
    __table_args__ = {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4", "mysql_collate": "utf8mb4_nopad_bin"}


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
    return create_async_engine(DATABASE_URL, pool_size=5, max_overflow=5, pool_pre_ping=True, pool_recycle=3600)


engine: AsyncEngine | None = _make_engine()
_sessionmaker = async_sessionmaker(engine, expire_on_commit=False) if engine else None


async def get_session() -> AsyncIterator[AsyncSession]:
    if _sessionmaker is None:
        raise RuntimeError("DATABASE_URL 이 설정되지 않았습니다")
    async with _sessionmaker() as session:
        yield session


async def init_schema() -> None:
    """테이블을 만들고, 기존 DB 에 없는 컬럼(NULL 허용)은 추가한다. 스키마가 바뀌어도 DB 를 지우고 다시 받지 않아도 된다."""
    if engine is None:
        return
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

        def add_missing(sync_conn):
            inspector = inspect(sync_conn)
            for table in Base.metadata.sorted_tables:
                have = {c["name"] for c in inspector.get_columns(table.name)}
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
