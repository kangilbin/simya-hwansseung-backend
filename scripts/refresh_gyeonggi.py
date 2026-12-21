"""경기도 버스(경기도_버스노선 조회 v2)를 받아 DB 에 반영한다. 서울 데이터(refresh_data.py)와 별도로, 같은 방식으로 돈다.

  .venv/bin/python scripts/refresh_gyeonggi.py              # 받은 만큼 DB 에 반영(끊겨도 다시 실행하면 이어받음)
  .venv/bin/python scripts/refresh_gyeonggi.py --dry-run    # 받기만 하고 DB 는 건드리지 않음
  옵션: --limit N  --restart(처음부터)  --force  --server URL(반영 후 서버 재로드)

- 노선 목록은 keyword=* 한 번으로 전체(약 3,200개). 노선마다 상세(첫차·막차)·정류장 2번씩 호출한다.
- 개발계정 한도(기능당 하루 1,000회)에 걸리면 멈춘다. 다음 날 다시 실행하면 남은 노선만 받는다.
- 우선순위: 광역·직행좌석·공항·좌석·일반 시내 → 마을·농어촌. 받은 노선은 바로 검색에 쓰인다.
- 정류소별 막차는 API 가 주지 않아 '노선의 상행/하행 첫차·막차 + 정류장 순번×2.2분'으로 추정한다(서울 버스처럼 실측값이 아님).
- 노선·정류장 id 는 서울 것과 겹치지 않게 'G' 를 붙인다.
"""
import argparse
import asyncio
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from app.core import config  # noqa: E402
from refresh_data import backup_db, reload_server, summarize, tag_hubs  # noqa: E402

BASE = "https://apis.data.go.kr/6410000/busrouteservice/v2"
DATA = Path(__file__).resolve().parents[1] / "data"
INDEX = DATA / "gg_route_index.json"
STAGING = DATA / "gg_routes.json"
VERSION = DATA / "data_version_gg.json"
STOP_MIN = 2.2  # 정류장 사이 평균 분(서울과 같은 추정값)
ERROR_STREAK_LIMIT = 3

# ⚠ 요금은 노선 종류별 대표값이며 실제 요금표와 대조가 필요하다(미검증).
FARE = {"일반형시내버스": 1500, "좌석형시내버스": 1500, "직행좌석형시내버스": 2800, "광역급행형시내버스": 3200,
        "마을버스": 1200, "일반형농어촌버스": 1500, "직행좌석형농어촌버스": 2800,
        "일반형 공항버스": 3000, "좌석형 공항버스": 3000, "리무진형 공항버스": 9000}
PRIORITY = ["광역급행형시내버스", "직행좌석형시내버스", "직행좌석형농어촌버스", "일반형 공항버스", "좌석형 공항버스", "리무진형 공항버스",
            "좌석형시내버스", "일반형시내버스", "마을버스", "일반형농어촌버스"]  # 일반형시외버스·유형 미상은 제외


class GgError(RuntimeError):
    pass


def call(c: httpx.Client, op: str, **p) -> dict:
    q = "&".join(f"{k}={v}" for k, v in {**p, "format": "json"}.items())
    r = c.get(f"{BASE}/{op}?serviceKey={config.SERVICE_KEY}&{q}", timeout=40)
    if r.status_code != 200:
        raise GgError(f"{op}: HTTP {r.status_code} {r.text[:100]}")
    resp = r.json().get("response", {})
    code = str((resp.get("msgHeader") or {}).get("resultCode"))
    if code not in ("0", "None"):
        raise GgError(f"{op}: {(resp.get('msgHeader') or {}).get('resultMessage')}")
    return resp.get("msgBody") or {}


def hm(s) -> int | None:
    s = str(s or "").strip()
    if len(s) >= 4 and s[2] == ":":
        return int(s[:2]) * 60 + int(s[3:5])
    return None


def build_route(c: httpx.Client, r: dict) -> dict | None:
    rid = r["routeId"]
    info = call(c, "getBusRouteInfoItemv2", routeId=rid).get("busRouteInfoItem") or {}
    stations = call(c, "getBusRouteStationListv2", routeId=rid).get("busRouteStationList") or []
    stations = sorted(stations if isinstance(stations, list) else [stations], key=lambda s: int(s["stationSeq"]))
    up = (hm(info.get("upFirstTime")), hm(info.get("upLastTime")))
    down = (hm(info.get("downFirstTime")), hm(info.get("downLastTime")))
    if not stations or (None in up and None in down):
        return None  # 정류장이나 시각이 없으면 추천에서 뺀다(운행 여부를 알 수 없는 노선)
    turn = next((int(s["turnSeq"]) for s in stations if s.get("turnSeq")), len(stations))
    stops = []
    for s in stations:
        seq = int(s["stationSeq"])
        first, last = (up if seq <= turn else down)
        base = seq - 1 if seq <= turn else seq - turn - 1
        off = round(base * STOP_MIN)
        stops.append({
            "id": f"G{s['stationId']}", "name": s["stationName"], "lat": float(s["y"]), "lng": float(s["x"]),
            "direction": str(info.get("endStationName", "")), "is_turn": s.get("turnYn") == "Y",
            "first_min": None if first is None else (first + off) % 1440,
            "last_min": None if last is None else (last + off) % 1440,
        })
    peek = info.get("peekAlloc")
    return {"id": f"G{rid}", "name": str(r["routeName"]), "fare": FARE.get(r["routeTypeName"], 1500),
            "interval_min": int(peek) if str(peek).isdigit() and int(peek) > 0 else 30,
            "kind": "regular", "route_type": str(r["routeTypeName"]), "stops": stops}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--restart", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--server")
    a = ap.parse_args()
    if not config.SERVICE_KEY:
        print("TAGO_SERVICE_KEY 가 backend/.env 에 없습니다.")
        return 1
    routes: dict[str, dict] = {} if a.restart or not STAGING.exists() else json.loads(STAGING.read_text())
    skipped: set[str] = set()
    with httpx.Client() as c:
        try:
            index = call(c, "getBusRouteListv2", keyword="*").get("busRouteList") or []
        except (GgError, httpx.HTTPError) as e:
            print(f"노선 목록 호출 실패: {e}")
            return 2
        INDEX.write_text(json.dumps(index, ensure_ascii=False))
        targets = sorted((r for r in index if r.get("routeTypeName") in PRIORITY),
                         key=lambda r: PRIORITY.index(r["routeTypeName"]))
        todo = [r for r in targets if f"G{r['routeId']}" not in routes]
        print(f"경기 노선 {len(index)}개 중 대상 {len(targets)}개, 받은 것 {len(targets) - len(todo)}개, 남은 것 {len(todo)}개")
        errs = done = 0
        stopped = False
        for r in (todo[: a.limit] if a.limit else todo):
            try:
                route = build_route(c, r)
                errs = 0
            except GgError as e:
                if "존재하지 않" in str(e):  # 폐지·예약 노선 등 데이터가 없는 노선은 건너뛴다(한도 문제가 아님)
                    skipped.add(str(r["routeId"]))
                    continue
                errs += 1
                print(f"  ! {r['routeName']}: {str(e)[:90]}")
                if errs >= ERROR_STREAK_LIMIT:
                    print("연속 실패 → 하루 호출 한도 등으로 보고 멈춥니다. 받은 것은 저장돼 있으니 내일 다시 실행하세요.")
                    stopped = True
                    break
                continue
            except (httpx.HTTPError, KeyError, ValueError) as e:
                errs += 1
                print(f"  ! {r['routeName']}: {str(e)[:90]}")
                if errs >= ERROR_STREAK_LIMIT:
                    print("연속 실패 → 하루 호출 한도 등으로 보고 멈춥니다. 받은 것은 저장돼 있으니 내일 다시 실행하세요.")
                    stopped = True
                    break
                continue
            if route:
                routes[route["id"]] = route
            else:
                skipped.add(str(r["routeId"]))
            done += 1
            if done % 25 == 0:
                STAGING.write_text(json.dumps(routes, ensure_ascii=False))
                print(f"  이번에 {done}개 받음 (누적 {len(routes)})")
            time.sleep(0.12)
    STAGING.write_text(json.dumps(routes, ensure_ascii=False))
    print(f"누적 {len(routes)}개 노선 (이번 실행 {done}개, 시각·정류장이 없어 제외 {len(skipped)}개)")
    if a.dry_run or a.limit and not routes:
        return 0
    from refresh_data import db_snapshot  # noqa: E402
    old = db_snapshot()
    gg_old = {k: v for k, v in old["routes"].items() if k.startswith("G")}
    lines, _ = summarize({"routes": gg_old, "stops": 0}, routes)
    print("\n[변경 요약(경기)]\n" + "\n".join(lines[:1] + lines[2:]))
    bk = backup_db()
    print(f"DB 백업: {bk.name if bk else '없음'}")
    from app.bus.repo import import_routes, prune_routes
    from app.db import models as _m  # noqa: F401
    from app.db import session as db

    async def apply():
        await db.init_schema()
        async for s in db.get_session():
            await import_routes(s, list(routes.values()))
            if not stopped and done == len(todo):  # 전부 받았을 때만 사라진 노선을 지운다
                await prune_routes(s, "regular", set(routes), id_prefix="G")
        await db.engine.dispose()
    asyncio.run(apply())
    print("DB 반영 완료")
    tag_hubs()
    VERSION.write_text(json.dumps({"updated_at": datetime.now().isoformat(timespec="seconds"), "routes": len(routes)}, ensure_ascii=False))
    if a.server:
        reload_server(a.server)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
