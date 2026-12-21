"""서울 버스 데이터를 한 번에 최신화한다. 이것 하나만 실행하면 된다.

  .venv/bin/python scripts/refresh_data.py            # 받기 → 검사 → DB 반영 → 거점 태깅 → 서버 재로드
  .venv/bin/python scripts/refresh_data.py --dry-run  # 받아서 변경 요약만 보고 DB 는 건드리지 않음
  옵션: --limit N(일부만, 시험용·DB 반영 안 함)  --restart(이어받기 버리고 처음부터)  --force(이상 데이터 검사 무시)
        --server http://127.0.0.1:8000(반영 후 이 서버에 재로드 요청. backend/.env 의 ADMIN_TOKEN 필요)

하는 일
  1. 노선 목록·노선별 정류장·정류소별 첫차/막차를 서울시 API 에서 받는다(노선마다 staging 파일에 저장 → 한도로 끊겨도 다시 실행하면 이어서 받는다)
  2. 이상 데이터 검사: 노선·정류장이 DB 보다 크게(10% 넘게) 줄었으면 API 장애로 보고 DB 를 건드리지 않는다
  3. DB 백업(data/backups, 최근 5개 보관) → 반영(없어진 노선·정류장은 삭제, 사람이 지정한 거점값 유지) → 거점 자동 태깅
  4. 변경 요약(추가/삭제 노선, 정류장 수 변화)을 출력하고 data/data_version.json 에 기록
  5. --server 를 주면 돌고 있는 서버가 서버 재시작 없이 새 데이터를 읽는다
호출 수: 노선 수 × 3 (서울시 개발계정은 기능당 하루 1,000회 → 노선 700개대에서 하루 1번 정도가 한계)
"""
import argparse
import asyncio
import json
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from app.bus import seoul_api  # noqa: E402
from app.core import config  # noqa: E402
from sync_seoul_night_routes import to_snapshot_route  # noqa: E402
from sync_seoul_regular_routes import FARE_BY_TYPE, SEOUL_TYPES, load_index  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
STAGING = DATA / "refresh_staging.json"
VERSION = DATA / "data_version.json"
BACKUPS = DATA / "backups"
SUBWAY_CSV = DATA / "subway_stations.csv"
NIGHT_FARE = 2500
MAX_SHRINK = 0.10          # 이 비율 넘게 줄면 이상 데이터로 본다
ERROR_STREAK_LIMIT = 3
KEEP_BACKUPS = 5


def classify(r: dict) -> str | None:
    """받을 대상이면 'night'/'regular', 아니면 None."""
    name = str(r.get("busRouteNm", ""))
    if name.startswith("N"):
        return "night"
    return "regular" if str(r.get("routeType")) in SEOUL_TYPES else None


def build_route(c: httpx.Client, r: dict, kind: str) -> dict:
    rid = str(r["busRouteId"])
    stations = seoul_api.list_stations(c, rid)
    info = seoul_api.route_info(c, rid)
    route = to_snapshot_route(r, stations, info)
    route["kind"] = kind
    route["route_type"] = str(r.get("routeType"))
    route["fare"] = NIGHT_FARE if kind == "night" else FARE_BY_TYPE.get(str(r.get("routeType")), 1500)
    times = seoul_api.stop_times(c, rid)
    for i, (s, st) in enumerate(zip(route["stops"], stations), start=1):
        t = times.get(int(st.get("seq", i)))
        if t and (not t[2] or t[2] == s["name"]):  # 정류소명이 다르면 순번이 어긋난 것 → 쓰지 않는다
            s["first_min"], s["last_min"] = t[0], t[1]
    return route


def fetch_all(a) -> tuple[dict[str, dict], bool]:
    """(받은 노선 {id: 노선}, 전부 받았는가)"""
    staged: dict = {}
    if STAGING.exists() and not a.restart:
        staged = json.loads(STAGING.read_text())
        print(f"이어받기: 이전에 받아 둔 노선 {len(staged.get('routes', {}))}개")
    routes: dict[str, dict] = staged.get("routes", {})
    with httpx.Client() as c:
        index = load_index(c, refresh=not staged)  # 새 실행이면 노선 목록부터 새로 받는다(신설·폐지 반영)
        if staged.get("index"):
            index = staged["index"]
        targets = [(r, k) for r in index if (k := classify(r))]
        STAGING.write_text(json.dumps({"index": index, "routes": routes}, ensure_ascii=False))
        todo = [(r, k) for r, k in targets if str(r["busRouteId"]) not in routes]
        print(f"대상 {len(targets)}개 노선 (심야 {sum(k == 'night' for _, k in targets)}) / 남은 것 {len(todo)}개")
        if a.limit:
            todo = todo[: a.limit]
        errs = 0
        for n, (r, kind) in enumerate(todo, 1):
            try:
                routes[str(r["busRouteId"])] = build_route(c, r, kind)
                errs = 0
            except (seoul_api.SeoulApiError, httpx.HTTPError) as e:
                errs += 1
                print(f"  ! {r['busRouteNm']}: {str(e)[:100]}")
                if errs >= ERROR_STREAK_LIMIT:
                    print("연속 실패 → 호출 한도·장애로 보고 중단합니다. 받은 것은 저장돼 있으니 나중에 다시 실행하세요.")
                    break
                continue
            if n % 20 == 0:
                STAGING.write_text(json.dumps({"index": index, "routes": routes}, ensure_ascii=False))
                print(f"  {n}/{len(todo)}")
            time.sleep(0.15)
    STAGING.write_text(json.dumps({"index": index, "routes": routes}, ensure_ascii=False))
    complete = all(str(r["busRouteId"]) in routes for r, _ in targets)
    return routes, complete


def db_snapshot() -> dict:
    """현재 DB 의 {노선id: (이름, 정류장 수)} 와 정류장 수."""
    path = DATA / "simya.db"
    if not path.exists():
        return {"routes": {}, "stops": 0}
    con = sqlite3.connect(path)
    try:
        routes = {rid: (nm, cnt) for rid, nm, cnt in con.execute(
            "select r.id, r.name, count(rs.seq) from bus_routes r left join bus_route_stops rs on rs.route_id=r.id group by r.id")}
        stops = con.execute("select count(*) from bus_stops").fetchone()[0]
    except sqlite3.OperationalError:  # 테이블 없음(처음 실행)
        routes, stops = {}, 0
    con.close()
    return {"routes": routes, "stops": stops}


def summarize(old: dict, new: dict[str, dict]) -> tuple[list[str], list[str]]:
    """변경 요약 줄들과 이상 징후(경고) 줄들."""
    lines, warns = [], []
    oldr = old["routes"]
    added = [new[i]["name"] for i in new if i not in oldr]
    removed = [oldr[i][0] for i in oldr if i not in new]
    changed = [f"{new[i]['name']}({oldr[i][1]}→{len(new[i]['stops'])}곳)" for i in new
               if i in oldr and oldr[i][1] != len(new[i]["stops"])]
    new_stops = len({s["id"] for r in new.values() for s in r["stops"]})
    with_time = sum(1 for r in new.values() if any(s.get("last_min") is not None for s in r["stops"]))
    lines.append(f"노선 {len(oldr)} → {len(new)}개 (추가 {len(added)}, 삭제 {len(removed)}, 정류장 수 변경 {len(changed)})")
    lines.append(f"정류장 {old['stops']} → {new_stops}곳")
    lines.append(f"정류소별 막차 시각이 있는 노선 {with_time}/{len(new)}개")
    for label, items in (("추가", added), ("삭제", removed), ("정류장 변경", changed)):
        if items:
            lines.append(f"  {label}: {', '.join(items[:15])}{' …' if len(items) > 15 else ''}")
    if oldr and len(new) < len(oldr) * (1 - MAX_SHRINK):
        warns.append(f"노선이 {len(oldr)}→{len(new)}개로 {MAX_SHRINK:.0%} 넘게 줄었습니다")
    if old["stops"] and new_stops < old["stops"] * (1 - MAX_SHRINK):
        warns.append(f"정류장이 {old['stops']}→{new_stops}곳으로 {MAX_SHRINK:.0%} 넘게 줄었습니다")
    if new and with_time < len(new) * 0.5:
        warns.append(f"막차 시각이 있는 노선이 {with_time}/{len(new)}개뿐입니다(시각 API 이상 가능성)")
    return lines, warns


def backup_db() -> Path | None:
    src = DATA / "simya.db"
    if not src.exists():
        return None
    BACKUPS.mkdir(exist_ok=True)
    dst = BACKUPS / f"simya-{datetime.now():%Y%m%d-%H%M%S}.db"
    s, d = sqlite3.connect(src), sqlite3.connect(dst)
    s.backup(d)  # 서버가 쓰는 중에도 일관된 사본
    s.close(), d.close()
    for old in sorted(BACKUPS.glob("simya-*.db"))[:-KEEP_BACKUPS]:
        old.unlink()
    return dst


async def apply_to_db(routes: dict[str, dict]) -> dict:
    from app.bus.repo import import_routes, prune_routes
    from app.db import models as _m  # noqa: F401
    from app.db import session as db

    await db.init_schema()
    pruned = {}
    async for s in db.get_session():
        await import_routes(s, list(routes.values()))
        for kind in ("night", "regular"):
            ids = {i for i, r in routes.items() if r["kind"] == kind}
            pruned[kind] = await prune_routes(s, kind, ids)
    await db.engine.dispose()
    return pruned


def tag_hubs() -> None:
    cmd = [sys.executable, str(ROOT / "scripts/tag_hubs.py")]
    if SUBWAY_CSV.exists():
        cmd += ["--subway-csv", str(SUBWAY_CSV)]
    else:
        print("  (data/subway_stations.csv 없음 → 지하철역 기준 없이 태깅)")
    r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    print("  " + (r.stdout.strip().splitlines() or ["(출력 없음)"])[0 if r.returncode else -1], "" if r.returncode == 0 else r.stderr[-200:])


def reload_server(url: str) -> None:
    if not config.ADMIN_TOKEN:
        print("서버 재로드 건너뜀: backend/.env 에 ADMIN_TOKEN 이 없습니다(서버를 다시 시작하면 반영됩니다)")
        return
    try:
        r = httpx.post(f"{url}/v1/admin/reload", headers={"X-Admin-Token": config.ADMIN_TOKEN}, timeout=60)
        print(f"서버 재로드: HTTP {r.status_code} {r.text[:80]}")
    except httpx.HTTPError as e:
        print(f"서버 재로드 실패({type(e).__name__}): 서버가 꺼져 있으면 다음 시작 때 새 데이터를 읽습니다")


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
    try:
        routes, complete = fetch_all(a)
    except seoul_api.SeoulApiError as e:
        print(f"노선 목록 호출 실패: {e}")
        return 2
    if not complete:
        print("아직 전부 받지 못했습니다 → DB 는 그대로 둡니다. 같은 명령을 다시 실행하면 이어서 받습니다.")
        return 3
    old = db_snapshot()
    lines, warns = summarize(old, routes)
    print("\n[변경 요약]\n" + "\n".join(lines))
    if warns and not a.force:
        print("\n[이상 데이터 — DB 를 건드리지 않았습니다]\n" + "\n".join(f"  ! {w}" for w in warns)
              + "\n  API 장애일 수 있습니다. 확인 후 정말 맞다면 --force 로 다시 실행하세요(받은 데이터는 staging 에 남아 있어 다시 받지 않습니다).")
        return 4
    if a.dry_run or a.limit:
        print("\n(--dry-run/--limit: DB 에 반영하지 않았습니다)")
        return 0
    bk = backup_db()
    print(f"\nDB 백업: {bk.name if bk else '없음(첫 실행)'}")
    pruned = asyncio.run(apply_to_db(routes))
    print(f"DB 반영 완료 (정리: 심야 노선 {pruned['night']['routes']}·일반 노선 {pruned['regular']['routes']}개, 정류장 {pruned['regular']['stops']}곳 삭제)")
    tag_hubs()
    ver = {"updated_at": datetime.now().isoformat(timespec="seconds"), "routes": len(routes),
           "stops": len({s["id"] for r in routes.values() for s in r["stops"]}), "summary": lines}
    VERSION.write_text(json.dumps(ver, ensure_ascii=False, indent=1))
    STAGING.unlink(missing_ok=True)  # 다음 실행은 새로 받는다
    if a.server:
        reload_server(a.server)
    print("\n최신화 완료:", ver["updated_at"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
