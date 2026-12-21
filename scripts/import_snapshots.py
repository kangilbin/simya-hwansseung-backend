"""받아 둔 스냅샷(data/night_routes.json, data/regular_routes.json)을 DB(data/simya.db)로 옮긴다. API 호출 없음.
사람이 지정한 거점(is_major_hub)과 자동 태깅 값은 보존된다.
사용: .venv/bin/python scripts/import_snapshots.py [--only night|regular]
"""
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.bus.repo import import_routes  # noqa: E402
from app.core.config import NIGHT_ROUTES_JSON  # noqa: E402
from app.db import models as _m  # noqa: E402,F401
from app.db import session as db  # noqa: E402

REGULAR_JSON = NIGHT_ROUTES_JSON.parent / "regular_routes.json"


async def main(only: str | None) -> None:
    async with db.engine.begin() as conn:
        await conn.run_sync(db.Base.metadata.create_all)
    async for sess in db.get_session():
        if only in (None, "night") and NIGHT_ROUTES_JSON.exists():
            raw = json.loads(NIGHT_ROUTES_JSON.read_text())
            for r in raw:
                r.setdefault("kind", "night")
            print(f"심야 {await import_routes(sess, raw)}개 노선 적재")
        if only in (None, "regular") and REGULAR_JSON.exists():
            raw = list(json.loads(REGULAR_JSON.read_text()).values())
            print(f"일반 {await import_routes(sess, raw)}개 노선 적재")
    await db.engine.dispose()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[sys.argv.index("--only") + 1] if "--only" in sys.argv else None))
