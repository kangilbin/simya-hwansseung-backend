"""요금 추정 보정용 내부 통계(비공개). 사용: .venv/bin/python scripts/stats.py"""
import asyncio
import sys
from pathlib import Path

from sqlalchemy import func, select

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.db import models as m  # noqa: E402
from app.db import session as db  # noqa: E402


async def main() -> None:
    if db.engine is None:
        print("DATABASE_URL 이 설정되지 않았습니다")
        return
    async with db.engine.connect() as c:
        n = await c.scalar(select(func.count()).select_from(m.FareReport))
        print("요금 제보 수:", n)
        if n:
            ratio = await c.scalar(select(func.avg(m.FareReport.actual_fare * 1.0 / m.FareReport.estimated_fare)))
            print(f"실제/추정 요금 평균 비율: {ratio:.3f}  (1.0 이면 정확, >1 이면 추정이 낮음)")
    await db.engine.dispose()


asyncio.run(main())
