"""서울 N버스 노선·정류장을 받아 data/night_routes.json 스냅샷으로 저장.
사용: .venv/bin/python scripts/sync_seoul_night_routes.py
"""
import asyncio
import json
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.bus import seoul_api  # noqa: E402
from app.core.config import NIGHT_ROUTES_JSON, SERVICE_KEY  # noqa: E402

FARE = 2500


def _hhmm_to_min(tm: str | None, default: int) -> int:
    """'20261218234000' → 23*60+40. 형식이 이상하면 기본값."""
    if tm and len(tm.strip()) >= 12 and tm.strip().isdigit():
        t = tm.strip()
        return int(t[8:10]) * 60 + int(t[10:12])
    return default


def _term(info: dict) -> int:
    t = str(info.get("term", "")).strip()
    return int(t) if t.isdigit() and int(t) > 0 else 30


def to_snapshot_route(route: dict, stations: list[dict], info: dict | None = None) -> dict:
    info = info or {}
    return {
        "interval_min": _term(info),
        "service_start_min": _hhmm_to_min(info.get("firstBusTm"), 23 * 60 + 30),
        "service_end_min": _hhmm_to_min(info.get("lastBusTm"), 5 * 60),
        "id": str(route["busRouteId"]),
        "name": route["busRouteNm"],
        "fare": FARE,
        "stops": [
            {
                "id": str(s["station"]),
                "name": s["stationNm"],
                "lat": float(s["gpsY"]),
                "lng": float(s["gpsX"]),
                "direction": s.get("direction", ""),
                "is_turn": s.get("transYn") == "Y",
            }
            for s in stations
        ],
    }


async def _write_db(raw: list[dict]) -> int:
    from app.bus.repo import import_routes
    from app.db import models as _m  # noqa: F401
    from app.db import session as db

    async with db.engine.begin() as conn:
        await conn.run_sync(db.Base.metadata.create_all)
        await db.prepare_postgis(conn)
    async for sess in db.get_session():
        n = await import_routes(sess, raw)
    await db.engine.dispose()
    return n


def _store(raw: list[dict]) -> None:
    """DB 가 설정돼 있으면 DB 에, 아니면 JSON 스냅샷 파일에 저장."""
    from app.core.config import DATABASE_URL

    if DATABASE_URL:
        n = asyncio.run(_write_db(raw))
        print(f"{n}개 노선을 DB 에 적재했습니다 (정류장의 거점 덮어쓰기 값은 유지)")
    else:
        NIGHT_ROUTES_JSON.parent.mkdir(exist_ok=True)
        NIGHT_ROUTES_JSON.write_text(json.dumps(raw, ensure_ascii=False))
        print(f"{len(raw)}개 노선 저장 → {NIGHT_ROUTES_JSON}")


def main() -> int:
    if "--from-json" in sys.argv:  # 이미 받아 둔 스냅샷을 API 호출 없이 DB 로 옮긴다
        _store(json.loads(NIGHT_ROUTES_JSON.read_text()))
        return 0
    if not SERVICE_KEY:
        print("TAGO_SERVICE_KEY 가 backend/.env 에 없습니다.")
        return 1
    out = []
    with httpx.Client() as c:
        try:
            routes = seoul_api.list_night_routes(c)
        except seoul_api.SeoulApiError as e:
            print(f"서울시 버스 API 호출 실패: {e}\n→ data.go.kr 에서 '서울특별시_노선정보조회 서비스' 활용신청이 필요합니다.")
            return 2
        for r in routes:
            out.append(
                to_snapshot_route(
                    r,
                    seoul_api.list_stations(c, r["busRouteId"]),
                    seoul_api.route_info(c, r["busRouteId"]),
                )
            )
            time.sleep(0.15)
    _store(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
