"""노선·정류장 DB 를 통째로 옮긴다. SQLite 파일 → MariaDB 이전과, 백업 파일 되돌리기에 같이 쓴다. API 호출 없음.

  python scripts/copy_db.py ~/Downloads/data/simya.db             # 파일 → .env 의 DATABASE_URL (비어 있는 DB 에만)
  python scripts/copy_db.py data/backups/simya-….db --replace     # 이미 있는 노선·정류장을 이 파일 내용으로 바꾼다

- 원본 파일은 읽기만 한다. 대상에는 한 번에 반영하므로(트랜잭션) 중간에 실패하면 이전 상태 그대로다.
- --replace 를 써도 대상 DB 에 사람이 지정해 둔 거점(is_major_hub, hub_note)은 남긴다.
"""
import argparse
import asyncio
import sys
from pathlib import Path

from sqlalchemy import Connection, create_engine, delete, func, insert, inspect, select, update

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.db import session as db  # noqa: E402
from app.db.models import StopRow  # noqa: E402

CHUNK = 2000


def copy_tables(src: Connection, dst: Connection) -> dict[str, int]:
    """모든 테이블을 외래키 순서대로 복사한다. 원본(옛 파일)에 없는 컬럼은 비워 둔다. 커밋은 호출자가 한다."""
    counts = {}
    inspector = inspect(src)
    for table in db.Base.metadata.sorted_tables:
        have = {c["name"] for c in inspector.get_columns(table.name)}
        rows = src.execute(select(*[c for c in table.columns if c.name in have])).mappings()
        n = 0
        while chunk := rows.fetchmany(CHUNK):
            dst.execute(insert(table), [dict(r) for r in chunk])
            n += len(chunk)
        counts[table.name] = n
    return counts


def replace_all(src: Connection, dst: Connection) -> dict[str, int]:
    """dst 의 내용을 src 로 바꾼다. 사람이 지정한 거점값은 되살린다."""
    manual = dst.execute(select(StopRow.id, StopRow.is_major_hub, StopRow.hub_note)
                         .where(StopRow.is_major_hub.is_not(None) | (StopRow.hub_note != ""))).all()
    for table in reversed(db.Base.metadata.sorted_tables):
        dst.execute(delete(table))
    counts = copy_tables(src, dst)
    for sid, hub, note in manual:
        dst.execute(update(StopRow).where(StopRow.id == sid).values(is_major_hub=hub, hub_note=note))
    return counts


def row_counts(con: Connection) -> dict[str, int]:
    return {t.name: con.execute(select(func.count()).select_from(t)).scalar_one() for t in db.Base.metadata.sorted_tables}


async def main(path: Path, replace: bool) -> int:
    if not path.is_file():
        print(f"파일이 없습니다: {path}")
        return 1
    if db.engine.url.database and db.engine.dialect.name == "sqlite" and Path(db.engine.url.database).resolve() == path.resolve():
        print("원본과 대상이 같은 파일입니다. .env 의 DATABASE_URL 을 확인하세요.")
        return 1
    print(f"대상: {db.engine.dialect.name} / {db.engine.url.database}")   # 계정·비밀번호는 출력하지 않는다
    src_engine = create_engine(f"sqlite:///file:{path.resolve()}?mode=ro&uri=true")
    try:
        await db.init_schema()
        async with db.engine.begin() as dst:
            before = await dst.run_sync(row_counts)
            if any(before.values()) and not replace:
                print(f"대상 DB 에 이미 데이터가 있어 멈췄습니다: {before}\n이 파일 내용으로 바꾸려면 --replace 를 붙이세요.")
                return 4
            with src_engine.connect() as src:
                copied = await dst.run_sync(lambda con: replace_all(src, con))
            after = await dst.run_sync(row_counts)
            if after != copied:
                raise RuntimeError(f"행 수가 다릅니다: 원본 {copied} / 대상 {after}")   # 예외가 나면 되돌려진다
    finally:
        src_engine.dispose()
        await db.engine.dispose()
    print("복사 완료: " + ", ".join(f"{k} {v:,}행" for k, v in copied.items()))
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("file", type=lambda p: Path(p).expanduser())
    ap.add_argument("--replace", action="store_true")
    a = ap.parse_args()
    raise SystemExit(asyncio.run(main(a.file, a.replace)))
