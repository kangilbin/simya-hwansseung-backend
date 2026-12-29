"""서울 버스 데이터를 한 번에 최신화한다. 이것 하나만 실행하면 된다.

  .venv/bin/python scripts/refresh_data.py            # 바뀐 것만 받기 → 검사 → DB 반영 → 거점 태깅 → 서버 재로드
  .venv/bin/python scripts/refresh_data.py --dry-run  # 무엇을 받을지·변경 요약만 보고 DB 는 건드리지 않음
  옵션: --full(전부 다시 받기)  --budget N(오래된 노선을 돌려가며 다시 받는 수, 기본 60)  --max-age D(며칠 지난 노선부터, 기본 30)
        --limit N(일부만, 시험용·DB 반영 안 함)  --force(이상 데이터 검사 무시)
        --server http://127.0.0.1:8000(반영 후 이 서버에 재로드 요청. backend/.env 의 ADMIN_TOKEN 필요)

호출을 줄이는 방식(평소 실행): 노선 목록(약 45회)만 매번 받아 신설·폐지·변경을 감지하고,
  ① 새 노선 ② 목록 정보가 바뀐 노선 ③ 마지막으로 받은 지 오래된 노선 일부(돌려가며)만 노선당 3회 호출한다.
  나머지는 DB 값을 그대로 쓴다. 상태는 data/refresh_state.json. 처음 한 번(전체)은 이전 방식과 같다.

하는 일
  1. 노선 목록을 받아 무엇을 다시 받을지 정하고, 그 노선의 정류장·정류소별 첫차/막차를 서울시 API 에서 받는다
  2. 이상 데이터 검사: 노선 목록이 DB 보다 크게(10% 넘게) 줄었으면 API 장애로 보고 DB 를 건드리지 않는다
  3. DB 백업(data/backups 에 SQLite 파일로, 최근 5개 보관. 되돌리기는 copy_db.py) → 반영(없어진 노선·정류장은 삭제, 사람이 지정한 거점값 유지) → 거점 자동 태깅
  4. 변경 요약(추가/삭제 노선, 정류장 수 변화)을 출력하고 data/data_version.json 에 기록
  5. --server 를 주면 돌고 있는 서버가 서버 재시작 없이 새 데이터를 읽는다
호출 수(평소): 45 + 받을 노선 수 × 3. 서울시 개발계정은 기능당 하루 1,000회.
"""
import argparse
import asyncio
import json
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import httpx
from sqlalchemy import Connection, create_engine, text

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from app.bus import seoul_api  # noqa: E402
from app.core import config  # noqa: E402
from copy_db import copy_tables, row_counts  # noqa: E402
from incremental import load_state, make_plan, save_state, signature  # noqa: E402
from sync_seoul_night_routes import to_snapshot_route  # noqa: E402
from sync_seoul_regular_routes import FARE_BY_TYPE, SEOUL_TYPES, load_index  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
STATE = DATA / "refresh_state.json"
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


def route_sig(r: dict) -> str:
    """노선 목록 항목에서 변경 감지용 서명. 첫차·막차는 날짜 부분이 매일 바뀌므로 시각(HHMM)만 쓴다."""
    tm = lambda v: str(v or "").strip()[8:12]  # noqa: E731
    return signature(r.get("busRouteNm"), r.get("routeType"), r.get("stStationNm"), r.get("edStationNm"),
                     r.get("term"), r.get("length"), tm(r.get("firstBusTm")), tm(r.get("lastBusTm")))


def fetch_routes(c: httpx.Client, todo: list[tuple[dict, str]]) -> tuple[dict[str, dict], bool]:
    """(받은 노선 {id: 노선}, 중단 없이 다 받았는가)"""
    routes: dict[str, dict] = {}
    errs = 0
    for n, (r, kind) in enumerate(todo, 1):
        try:
            routes[str(r["busRouteId"])] = build_route(c, r, kind)
            errs = 0
        except (seoul_api.SeoulApiError, httpx.HTTPError) as e:
            errs += 1
            print(f"  ! {r['busRouteNm']}: {str(e)[:100]}")
            if errs >= ERROR_STREAK_LIMIT:
                print("연속 실패 → 호출 한도·장애로 보고 중단합니다. 받은 것은 DB 에 반영하고, 나머지는 다음 실행 때 받습니다.")
                return routes, False
            continue
        if n % 20 == 0:
            print(f"  {n}/{len(todo)}")
        time.sleep(0.15)
    return routes, True


def run_db(fn):
    """fn(동기 Connection) 을 앱과 같은 DB 에서 실행한다. asyncio.run 마다 이벤트 루프가 달라 연결을 남기지 않는다."""
    from app.db import session as db

    async def go():
        await db.init_schema()
        try:
            async with db.engine.connect() as con:
                return await con.run_sync(fn)
        finally:
            await db.engine.dispose()
    return asyncio.run(go())


def db_snapshot(scope: str = "seoul") -> dict:
    """현재 DB 의 {노선id: (이름, 정류장 수)} 와 정류장 수. scope: seoul(서울 버스) / G(경기 버스) / S(지하철).
    서울 버스는 id 가 숫자이고 경기는 'G', 지하철은 'S' 로 시작한다."""
    where = {"seoul": "r.id not like 'G%' and r.id not like 'S%'", "G": "r.id like 'G%'", "S": "r.id like 'S%'"}[scope]

    def read(con: Connection) -> dict:
        routes = {rid: (nm, cnt) for rid, nm, cnt in con.execute(text(
            f"select r.id, r.name, count(rs.seq) from bus_routes r left join bus_route_stops rs on rs.route_id=r.id where {where} group by r.id, r.name"))}
        stops = con.execute(text(
            f"select count(distinct rs.stop_id) from bus_route_stops rs join bus_routes r on r.id=rs.route_id where {where}")).scalar_one()
        return {"routes": routes, "stops": stops}
    return run_db(read)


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


def write_backup(con: Connection) -> Path | None:
    """지금 DB 를 SQLite 파일 하나로 떠 둔다(DB 종류와 상관없이 같은 형식). 되돌리기: copy_db.py 파일 --replace"""
    from app.db.session import Base

    if not any(row_counts(con).values()):
        return None
    BACKUPS.mkdir(parents=True, exist_ok=True)
    dst = BACKUPS / f"simya-{datetime.now():%Y%m%d-%H%M%S}.db"
    part = dst.with_suffix(".part")   # 뜨다가 멈춘 파일이 정상 백업으로 보이지 않게 한다
    part.unlink(missing_ok=True)
    engine = create_engine(f"sqlite:///{part}")
    with engine.begin() as out:
        Base.metadata.create_all(out)
        copy_tables(con, out)
    engine.dispose()
    part.rename(dst)
    for old in sorted(BACKUPS.glob("simya-*.db"))[:-KEEP_BACKUPS]:
        old.unlink()
    return dst


def backup_db() -> Path | None:
    return run_db(write_backup)


async def apply_to_db(routes: dict[str, dict], keep_by_kind: dict[str, set[str]]) -> dict:
    """routes: 이번에 받은 노선(반영). keep_by_kind: 목록에 아직 있는 노선 id(이게 아닌 같은 종류의 노선은 삭제)."""
    from app.bus.repo import import_routes, prune_routes
    from app.db import models as _m  # noqa: F401
    from app.db import session as db

    await db.init_schema()
    pruned = {}
    async for s in db.get_session():
        if routes:
            await import_routes(s, list(routes.values()))
        for kind, ids in keep_by_kind.items():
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
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--budget", type=int, default=60)
    ap.add_argument("--max-age", type=int, default=30)
    ap.add_argument("--limit", type=int)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--server")
    a = ap.parse_args()
    if not config.SERVICE_KEY:
        print("TAGO_SERVICE_KEY 가 backend/.env 에 없습니다.")
        return 1
    now = datetime.now()
    if now.weekday() >= 5:
        print("주의: 주말에 받으면 평일 칸에 주말 시각이 들어갈 수 있습니다(주말 값은 refresh_seoul_weekend.py).")
    old = db_snapshot("seoul")
    state = load_state(STATE)
    with httpx.Client() as c:
        try:
            index = load_index(c, refresh=True)  # 신설·폐지·변경을 감지하려고 목록은 매번 받는다(약 45회)
        except seoul_api.SeoulApiError as e:
            print(f"노선 목록 호출 실패: {e}")
            return 2
        rows = {str(r["busRouteId"]): (r, k) for r in index if (k := classify(r))}
        targets = {rid: route_sig(r) for rid, (r, _) in rows.items()}
        # 이상 데이터 검사는 아무것도 받기 전에 한다(API 장애로 목록이 줄었으면 호출도 낭비하지 않는다)
        if old["routes"] and len(targets) < len(old["routes"]) * (1 - MAX_SHRINK) and not a.force:
            print(f"[이상 데이터 — 아무것도 바꾸지 않았습니다]\n  ! 노선 목록이 {len(old['routes'])}→{len(targets)}개로 {MAX_SHRINK:.0%} 넘게 줄었습니다. "
                  "API 장애일 수 있습니다. 확인 후 정말 맞다면 --force 로 다시 실행하세요.")
            return 4
        if a.full:
            plan = [(rid, "full") for rid in targets]
        else:
            plan = make_plan(targets, state, set(old["routes"]), now, budget=a.budget, max_age_days=a.max_age)
        reasons = {k: sum(1 for _, why in plan if why == k) for k in ("new", "changed", "stale", "full")}
        removed = [old["routes"][i][0] for i in old["routes"] if i not in targets]
        print(f"노선 {len(old['routes'])} → {len(targets)}개 (신설 {sum(i not in old['routes'] for i in targets)}, 폐지 {len(removed)})")
        print(f"받을 노선 {len(plan)}개: 새 노선 {reasons['new']} / 바뀐 노선 {reasons['changed']} / 오래된 노선 {reasons['stale']}"
              + (f" / 전체 {reasons['full']}" if reasons["full"] else "")
              + f"  → 예상 호출 약 {len(plan) * 3 + 45}회 (전체를 받으면 약 {len(targets) * 3 + 45}회)")
        if a.dry_run or a.limit:
            if removed:
                print(f"  폐지될 노선: {', '.join(removed[:15])}{' …' if len(removed) > 15 else ''}")
            print("\n(--dry-run/--limit: 받지 않았고 DB 에도 반영하지 않았습니다)")
            return 0
        todo = [rows[rid] for rid, _ in plan]
        routes, finished = fetch_routes(c, todo)
    if not routes and not removed and not any(i not in old["routes"] for i in targets):
        print("바뀐 것이 없습니다. DB 는 그대로입니다.")
        return 0
    bk = backup_db()
    print(f"\nDB 백업: {bk.name if bk else '없음(첫 실행)'}")
    keep = {k: {rid for rid, (_, kk) in rows.items() if kk == k} for k in ("night", "regular")}
    pruned = asyncio.run(apply_to_db(routes, keep))
    for rid in routes:
        state[rid] = {"sig": targets[rid], "at": now.isoformat()}
    for rid in [r for r in state if r not in targets]:
        del state[rid]  # 폐지된 노선
    save_state(STATE, state)
    print(f"DB 반영 완료: 받은 노선 {len(routes)}개 반영, 폐지 정리 심야 {pruned['night']['routes']}·일반 {pruned['regular']['routes']}개, 정류장 {pruned['regular']['stops']}곳 삭제")
    if routes or removed:
        tag_hubs()
    snap = db_snapshot("seoul")
    ver = {"updated_at": now.isoformat(timespec="seconds"), "routes": len(snap["routes"]), "stops": snap["stops"],
           "fetched": len(routes), "complete": finished}
    VERSION.write_text(json.dumps(ver, ensure_ascii=False, indent=1))
    if a.server:
        reload_server(a.server)
    print("\n최신화 완료:" if finished else "\n일부만 최신화(나머지는 다음 실행 때):", ver["updated_at"])
    return 0 if finished else 3


if __name__ == "__main__":
    raise SystemExit(main())
