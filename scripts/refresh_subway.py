"""지하철 열차시간표(서울교통공사_열차시간표 getTrainSch)를 받아 '지하철 노선'으로 DB 에 반영한다.

  .venv/bin/python scripts/refresh_subway.py             # 바뀐 노선만 받기 → DB 반영 → 거점 태깅
  .venv/bin/python scripts/refresh_subway.py --dry-run   # 받기·변환만, DB 는 건드리지 않음
  옵션: --full(전부 다시 받기)  --max-age D(캐시를 믿는 최대 일수, 기본 30)  --server URL(반영 후 서버 재로드)

호출을 줄이는 방식: 노선·방향(68곳)마다 '전체 건수'만 1회 확인해서(numOfRows=1) 캐시와 같고 max-age 이내면 캐시를 그대로 쓴다.
  건수가 달라졌거나(시간표 개편) 캐시가 오래됐을 때만 그 노선·방향을 다시 받는다. 시간표가 그대로면 약 68회, 처음 전체는 약 200회.

- 열차마다 지나는 역과 시각이 있어서, 같은 역 순서를 가진 열차를 하나의 '노선'으로 묶는다(예: 1호선 인천→동묘앞행).
  덕분에 '막차가 구로까지만 가는' 경우도 노선별 막차로 정확히 구분된다. 정류장(역) 사이 시간도 실제 시간표에서 계산한다.
- 평일(`평일`)과 주말·공휴일(`주말`) 시간표를 모두 받는다. 오늘 날짜를 searchDt 로 넣어 현재 유효한 시간표만 받는다.
- 역 좌표는 data/subway_stations.csv(역사마스터)와 역 코드·이름으로 맞춘다. 못 맞춘 역은 빼고 시간으로 다시 계산한다.
"""
import argparse
import asyncio
import csv
import hashlib
import json
import re
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from app.core import config  # noqa: E402
from refresh_data import backup_db, db_snapshot, reload_server, summarize, tag_hubs  # noqa: E402

URL = "https://apis.data.go.kr/B553766/schedule/getTrainSch"
DATA = Path(__file__).resolve().parents[1] / "data"
RAW = DATA / "subway_rows"
OUT = DATA / "subway_routes.json"
STATIONS = DATA / "subway_stations.csv"
KRIC = DATA / "kric_rows.json"   # API 에 없는 경의중앙선·경강선(scripts/import_kric.py)
LINES = ["1호선", "2호선", "3호선", "4호선", "5호선", "6호선", "7호선", "8호선", "9호선", "신분당선", "공항철도", "경의선",
         "수인분당선", "경춘선", "신림선", "서해선", "의정부경전철",
         "인천선", "인천2호선", "우이신설경전철", "김포도시철도", "용인경전철"]
# API 가 쓰는 이름 → 화면에 보일 이름(다르게 조회하면 결과가 0건이다)
DISPLAY = {"인천선": "인천1호선", "우이신설경전철": "우이신설선", "김포도시철도": "김포골드라인", "용인경전철": "에버라인"}
DIRECTIONS = ["상행", "하행", "내선", "외선"]
# ⚠ 요금은 기본요금 대표값이며 거리 비례·노선별 추가요금은 반영하지 않았다(미검증)
FARE = {"신분당선": 2550}
BASE_FARE = 1550
WEEKDAY = "평일"
WEEKEND = "주말"   # 토·일·공휴일이 하나로 온다(공휴일은 앱 서버가 날짜로 판단)


def day_min(t: str | None) -> int | None:
    """'23:54:30' → 분. 새벽(0~3시)은 전날 운행의 연장이라 24시간을 더해 정렬한다."""
    if not t or len(t) < 5 or t[2] != ":":
        return None
    h, m = int(t[:2]), int(t[3:5])
    return (h + 24 if h < 4 else h) * 60 + m


def _query(line: str, ud: str, today: str, page: int, size: int, day: str = WEEKDAY) -> str:
    return (f"{URL}?serviceKey={config.SERVICE_KEY}&dataType=JSON&pageNo={page}&numOfRows={size}&tmprTmtblYn=N"
            f"&upbdnbSe={quote(ud)}&wkndSe={quote(day)}&lineNm={quote(line)}&searchDt={quote(today + 'T12:00:00')}")


def probe_total(c: httpx.Client, line: str, ud: str, today: str, day: str = WEEKDAY) -> int:
    """전체 건수만 확인한다(호출 1회)."""
    r = c.get(_query(line, ud, today, 1, 1, day), timeout=60)
    if r.status_code != 200:
        raise RuntimeError(f"{line} {ud}: HTTP {r.status_code} {r.text[:100]}")
    return int(((r.json().get("response") or {}).get("body") or {}).get("totalCount", 0) or 0)


def fetch_line(c: httpx.Client, line: str, ud: str, today: str, full: bool, max_age: int, stats: dict, day: str = WEEKDAY) -> list[dict]:
    RAW.mkdir(exist_ok=True)
    f = RAW / (f"{line}-{ud}.json" if day == WEEKDAY else f"{line}-{ud}-{day}.json")
    if f.exists() and not full:
        cached = json.loads(f.read_text())
        if isinstance(cached, list) and (datetime.now().timestamp() - f.stat().st_mtime) < 2 * 86400:
            # 이전 형식(목록만 저장)이 최근 것이면 건수만 확인해 새 형식으로 바꾼다(전체를 다시 받지 않는다)
            stats["calls"] += 1
            cached = {"total": probe_total(c, line, ud, today, day),
                      "fetched": datetime.fromtimestamp(f.stat().st_mtime).isoformat(timespec="seconds"), "rows": cached}
            f.write_text(json.dumps(cached, ensure_ascii=False))
        if isinstance(cached, dict) and cached.get("total") is not None:  # 이전 형식(목록만 저장)은 건수를 몰라 한 번 다시 받는다
            age = (datetime.now() - datetime.fromisoformat(cached["fetched"])).days
            stats["calls"] += 1
            if age <= max_age and probe_total(c, line, ud, today, day) == cached["total"]:
                stats["reused"] += 1
                return cached["rows"]
    rows, page = [], 1
    total = 0
    while True:
        r = c.get(_query(line, ud, today, page, 1000, day), timeout=90)
        stats["calls"] += 1
        if r.status_code != 200:
            raise RuntimeError(f"{line} {ud} p{page}: HTTP {r.status_code} {r.text[:100]}")
        body = (r.json().get("response") or {}).get("body") or {}
        items = (body.get("items") or {}).get("item", []) if isinstance(body.get("items"), dict) else []
        items = items if isinstance(items, list) else [items]
        rows += [x for x in items if x.get("lineNm") == line]  # 'lineNm=1호선'은 인천1호선도 포함해 검색되므로 정확히 일치만 쓴다
        total = int(body.get("totalCount", 0) or 0)
        if page * 1000 >= total or not items:
            break
        page += 1
        time.sleep(0.1)
    stats["fetched"] += 1
    f.write_text(json.dumps({"total": total, "fetched": datetime.now().isoformat(timespec="seconds"), "rows": rows}, ensure_ascii=False))
    return rows


def load_coords() -> tuple[dict[str, tuple[float, float]], dict[str, tuple[float, float]]]:
    by_code, by_name = {}, {}
    for r in csv.DictReader(open(STATIONS, encoding="utf-8-sig")):
        xy = (float(r["환승역Y좌표"]), float(r["환승역X좌표"]))
        by_code[r["외구간_역_수"].strip()] = xy
        by_name.setdefault(re.sub(r"\(.*\)|역$", "", r["역한글명칭"]).strip(), xy)
    return by_code, by_name


def station_name(n: str) -> str:
    m = re.match(r"^(.*?)(\(.*\))?$", n)
    base = m.group(1)
    return (base if base.endswith("역") else base + "역") + (m.group(2) or "")


def build_routes(rows_by_key: dict[tuple[str, str], list[dict]]) -> tuple[dict[str, dict], dict]:
    by_code, by_name = load_coords()
    stats = {"stations": set(), "matched": set(), "patterns": 0, "trains": 0}
    patterns: dict[tuple, list[list[tuple]]] = {}
    for (line, ud), rows in rows_by_key.items():
        latest: dict[tuple, dict] = {}
        for r in rows:  # 유효 시작일이 다른 같은 열차가 겹치면 더 최근 것만
            k = (r["trainno"], r["stnCd"])
            if k not in latest or (r.get("vldBgngDt") or "") > (latest[k].get("vldBgngDt") or ""):
                latest[k] = r
        trains: dict[str, list[dict]] = {}
        for r in latest.values():
            trains.setdefault(f"{r['trainno']}|{r.get('dptreStnCd')}|{r.get('arvlStnCd')}", []).append(r)
        for rs in trains.values():
            seq = sorted(rs, key=lambda r: (day_min(r.get("trainDptreTm")) or day_min(r.get("trainArvlTm")) or 0))
            if len(seq) < 2:
                continue
            stats["trains"] += 1
            key = (line, ud, tuple(r["stnCd"] for r in seq), seq[-1]["stnNm"])
            patterns.setdefault(key, []).append([(r["stnCd"], r["stnNm"], day_min(r.get("trainDptreTm")), day_min(r.get("trainArvlTm"))) for r in seq])
    routes: dict[str, dict] = {}
    for (line, ud, codes, dest), trains in patterns.items():
        label = DISPLAY.get(line, line)
        stops, keep_idx = [], []
        for i, code in enumerate(codes):
            name = trains[0][i][1]
            stats["stations"].add(code)
            xy = by_code.get(code) or by_name.get(re.sub(r"\(.*\)|역$", "", name).strip())
            if not xy:
                continue
            stats["matched"].add(code)
            deps = [t[i][2] if t[i][2] is not None else t[i][3] for t in trains]
            deps = [d for d in deps if d is not None]
            stops.append({"id": f"S{code}", "name": station_name(name), "lat": xy[0], "lng": xy[1], "direction": dest,
                          "is_turn": False, "first_min": min(deps) % 1440, "last_min": max(deps) % 1440,
                          "departs": sorted(set(deps))})   # 열차 시간표(분, 새벽은 +1440): 다음 열차·시간표 화면에 쓴다
            keep_idx.append(i)
        if len(stops) < 2:
            continue
        spans = [(t[-1][3] or t[-1][2]) - (t[0][2] or t[0][3]) for t in trains if (t[-1][3] or t[-1][2]) and (t[0][2] or t[0][3])]
        per_stop = max(1.0, statistics.median(spans) / (len(stops) - 1)) if spans else 2.0
        firsts = sorted(t[0][2] for t in trains if t[0][2] is not None)
        late = [b - a for a, b in zip(firsts, firsts[1:]) if a >= 22 * 60 and b - a > 0]
        gaps = late or [b - a for a, b in zip(firsts, firsts[1:]) if b - a > 0]
        interval = int(min(60, max(3, statistics.median(gaps)))) if gaps else 10
        rid = "S" + hashlib.md5(repr((line, ud, codes)).encode()).hexdigest()[:10]
        routes[rid] = {"id": rid, "name": f"{label} {dest}행", "fare": FARE.get(line, BASE_FARE), "interval_min": interval,
                       "avg_stop_minutes": round(per_stop, 2), "kind": "subway", "route_type": label, "stops": stops}
    stats["patterns"] = len(routes)
    return routes, stats


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--max-age", type=int, default=30)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--server")
    ap.add_argument("--offline", action="store_true", help="API 를 부르지 않고 data/subway_rows 에 저장된 것만으로 다시 만든다")
    a = ap.parse_args()
    if not config.SERVICE_KEY:
        print("TAGO_SERVICE_KEY 가 backend/.env 에 없습니다.")
        return 1
    today = datetime.now().strftime("%Y-%m-%d")
    stats = {"calls": 0, "reused": 0, "fetched": 0}

    def collect(c: httpx.Client, day: str) -> dict | None:
        """모든 노선·방향의 시간표 행을 모은다. 실패하면 None(받은 것은 파일에 저장돼 있어 다시 실행하면 이어받는다)."""
        out = {}
        for line in LINES:
            for ud in DIRECTIONS:
                try:
                    if a.offline:   # 저장된 파일만 읽는다(호출 0회)
                        f = RAW / (f"{line}-{ud}.json" if day == WEEKDAY else f"{line}-{ud}-{day}.json")
                        cached = json.loads(f.read_text()) if f.exists() else {}
                        rows = cached.get("rows", []) if isinstance(cached, dict) else cached
                    else:
                        rows = fetch_line(c, line, ud, today, a.full, a.max_age, stats, day)
                except (RuntimeError, httpx.HTTPError) as e:
                    print(f"  ! {day} {line} {ud}: {str(e)[:100]}\n받은 것은 data/subway_rows 에 저장돼 있어요. 다시 실행하면 이어받습니다.")
                    return None
                if rows:
                    out[(line, ud)] = rows
                    print(f"  [{day}] {line} {ud}: {len(rows)}행")
        return out

    with httpx.Client() as c:
        rows_by_key = collect(c, WEEKDAY)
        if rows_by_key is None:
            return 3
        weekend_rows = collect(c, WEEKEND)
        if weekend_rows is None:
            return 3
    if KRIC.exists():
        kric = json.loads(KRIC.read_text())
        for target, day in ((rows_by_key, WEEKDAY), (weekend_rows, WEEKEND)):
            target.update({(line, "KRIC"): rows for line, rows in kric.get(day, {}).items()})
    else:
        print("data/kric_rows.json 이 없어 경의중앙선·경강선이 빠집니다(scripts/import_kric.py 를 먼저 실행하세요).")
    print(f"\n호출 {stats['calls']}회: 캐시 재사용 {stats['reused']}곳 / 새로 받음 {stats['fetched']}곳")
    routes, st = build_routes(rows_by_key)
    if weekend_rows:   # 같은 노선(호선·방향·역 순서)의 주말 출발 시각을 역별로 붙인다. 평일에 없는 패턴은 무시한다
        wk_routes, _ = build_routes(weekend_rows)
        # 주말은 운행 패턴(역 순서)이 평일과 달라 노선이 통째로 같지 않을 수 있다 → ① 같은 노선(id) ② 같은 노선명(호선+행선지)의 같은 역 순으로 붙인다
        by_name: dict[tuple[str, str], set[int]] = {}
        for w in wk_routes.values():
            for s in w["stops"]:
                by_name.setdefault((w["name"], s["id"]), set()).update(s["departs"])
        stops_total = stops_hit = 0
        for rid, r in routes.items():
            same = {s["id"]: s["departs"] for s in (wk_routes.get(rid) or {}).get("stops", [])}
            for s in r["stops"]:
                stops_total += 1
                d = same.get(s["id"]) or sorted(by_name.get((r["name"], s["id"]), ()))
                if d:
                    s["departs_we"] = list(d)
                    stops_hit += 1
        print(f"주말 시간표를 붙인 정류장: {stops_hit}/{stops_total}")
    OUT.write_text(json.dumps(routes, ensure_ascii=False))
    print(f"\n열차 {st['trains']}대 → 노선 {st['patterns']}개, 역 {len(st['stations'])}곳 중 좌표 맞춤 {len(st['matched'])}곳")
    sub_old = db_snapshot("S")["routes"]
    lines, warns = summarize({"routes": sub_old, "stops": 0}, routes)
    print("\n[변경 요약(지하철)]\n" + "\n".join(lines[:1] + lines[2:]))
    if a.dry_run:
        return 0
    if sub_old and len(routes) < len(sub_old) * 0.8 and not a.force:
        print("노선이 20% 넘게 줄어 이상 데이터로 보고 DB 를 건드리지 않았습니다(--force 로 무시).")
        return 4
    bk = backup_db()
    print(f"DB 백업: {bk.name if bk else '없음'}")
    from app.bus.repo import import_routes, prune_routes
    from app.db import models as _m  # noqa: F401
    from app.db import session as db

    async def apply():
        await db.init_schema()
        async for s in db.get_session():
            await import_routes(s, list(routes.values()))
            await prune_routes(s, "subway", set(routes), id_prefix="S")
        await db.engine.dispose()
    asyncio.run(apply())
    print("DB 반영 완료")
    tag_hubs()
    (DATA / "data_version_subway.json").write_text(json.dumps({"updated_at": datetime.now().isoformat(timespec="seconds"), "routes": len(routes)}, ensure_ascii=False))
    if a.server:
        reload_server(a.server)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
