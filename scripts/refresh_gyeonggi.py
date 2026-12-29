"""경기도 버스를 GBIS 기반정보 파일(경기도_기반정보 관리)로 통째로 받아 DB 에 반영한다. 서울 데이터(refresh_data.py)와 별도로 돈다.

  .venv/bin/python scripts/refresh_gyeonggi.py              # 전체 파일 받기 → 검사 → DB 백업·반영 → 거점 태깅
  .venv/bin/python scripts/refresh_gyeonggi.py --dry-run    # 받아서 변경 요약만 보고 DB 는 건드리지 않음
  옵션: --force(이상 데이터 검사 무시)  --server URL(반영 후 서버 재로드)

- API 호출은 1회(파일 다운로드 주소 받기, 개발계정 하루 100회). 파일(노선·노선별 정류장)은 그 주소에서 받는다.
- 매번 전 노선을 받으므로 중간 정류장 신설·첫막차 변경도 바로 반영된다.
- 정류소별 막차는 파일에도 없어 '노선의 상행/하행 첫차·막차 + 정류장 순번×2.2분'으로 추정한다(서울 버스처럼 실측값이 아님).
- 토(sat)·일(sun)·공휴일(we) 첫막차도 반영한다. 값이 비어 있는 방향은 평일 시각을 쓴다(we=공휴일은 필드 이름과 값으로 본 추정).
- 노선·정류장 id 는 서울 것과 겹치지 않게 'G' 를 붙인다.
"""
import argparse
import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from app.core import config  # noqa: E402
from refresh_data import backup_db, db_snapshot, reload_server, summarize, tag_hubs  # noqa: E402

URL = "https://apis.data.go.kr/6410000/baseinfoservice/v2/getBaseInfoItemv2"
DATA = Path(__file__).resolve().parents[1] / "data"
RAW = DATA / "gg_base"
VERSION = DATA / "data_version_gg.json"
STOP_MIN = 2.2  # 정류장 사이 평균 분(서울과 같은 추정값)
MAX_SHRINK = 0.2

# routeTypeCd → 노선 유형. 여기 없는 코드(일반형시외버스·유형 미상)는 제외
ROUTE_TYPES = {"11": "직행좌석형시내버스", "12": "좌석형시내버스", "13": "일반형시내버스", "14": "광역급행형시내버스",
               "21": "직행좌석형농어촌버스", "23": "일반형농어촌버스", "30": "마을버스",
               "51": "리무진형 공항버스", "52": "좌석형 공항버스", "53": "일반형 공항버스"}
# ⚠ 요금은 노선 종류별 대표값이며 실제 요금표와 대조가 필요하다(미검증).
FARE = {"일반형시내버스": 1500, "좌석형시내버스": 1500, "직행좌석형시내버스": 2800, "광역급행형시내버스": 3200,
        "마을버스": 1200, "일반형농어촌버스": 1500, "직행좌석형농어촌버스": 2800,
        "일반형 공항버스": 3000, "좌석형 공항버스": 3000, "리무진형 공항버스": 9000}


def parse(data: bytes) -> list[dict]:
    """기반정보 파일: 행은 '^', 칸은 '|' 로 나뉘고 첫 행이 칸 이름이다."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode("cp949")
    rows = [r.split("|") for r in text.split("^") if r.strip()]
    if not rows:
        return []
    head = rows[0]
    bad = sum(1 for r in rows[1:] if len(r) != len(head))
    if bad > len(rows) * 0.01:
        raise ValueError(f"칸 수가 맞지 않는 행이 {bad}개(파일 형식이 바뀐 것으로 보임)")
    return [dict(zip(head, r)) for r in rows[1:] if len(r) == len(head)]


def hm(s) -> int | None:
    s = str(s or "").strip()
    if len(s) >= 4 and s[2] == ":":
        return int(s[:2]) * 60 + int(s[3:5])
    return None


DAY_PREFIX = {"sat": "sat", "sun": "sun", "hol": "we"}  # 요일 구분 → 파일 칸 이름 앞부분


def day_times(route: dict, way: str) -> dict[str, tuple[int, int]]:
    """way(up|down) 방향의 토·일·공휴일 (기점 첫차, 막차). 첫차·막차가 모두 있는 요일만."""
    out = {}
    for day, prefix in DAY_PREFIX.items():
        name = prefix + way.capitalize()
        first, last = hm(route.get(f"{name}FirstTime")), hm(route.get(f"{name}LastTime"))
        if first is not None and last is not None:
            out[day] = (first, last)
    return out


def build_routes(route_rows: list[dict], station_rows: list[dict]) -> dict[str, dict]:
    """노선 파일 + 노선별 정류장 파일 → {G노선id: DB 반영용 dict}. 정류장이나 시각이 없는 노선은 뺀다."""
    seqs: dict[str, list[dict]] = {}
    for s in station_rows:
        seqs.setdefault(s["routeId"], []).append(s)
    out: dict[str, dict] = {}
    for r in route_rows:
        kind = ROUTE_TYPES.get(r["routeTypeCd"])
        stations = sorted(seqs.get(r["routeId"], []), key=lambda s: int(s["staOrder"]))
        up = (hm(r.get("upFirstTime")), hm(r.get("upLastTime")))
        down = (hm(r.get("downFirstTime")), hm(r.get("downLastTime")))
        if kind is None or not stations or (None in up and None in down):
            continue  # 운행 여부를 알 수 없는 노선은 추천에서 뺀다
        turn = int(r["turnSeq"]) if r.get("turnSeq", "").isdigit() and int(r["turnSeq"]) > 0 else len(stations)
        up_days, down_days = day_times(r, "up"), day_times(r, "down")
        stops = []
        for s in stations:
            seq = int(s["staOrder"])
            first, last = (up if seq <= turn else down)
            off = round((seq - 1 if seq <= turn else seq - turn - 1) * STOP_MIN)
            stops.append({
                "id": f"G{s['stationId']}", "name": s["stationName"], "lat": float(s["y"]), "lng": float(s["x"]),
                "direction": r.get("endStationName", ""), "is_turn": seq == turn and r.get("turnSeq") == str(seq),
                "first_min": None if first is None else (first + off) % 1440,
                "last_min": None if last is None else (last + off) % 1440,
                "day_windows": {d: [(f + off) % 1440, (l + off) % 1440]
                                for d, (f, l) in (up_days if seq <= turn else down_days).items()},
            })
        peek = r.get("peekAlloc", "")
        out[f"G{r['routeId']}"] = {
            "id": f"G{r['routeId']}", "name": r["routeName"], "fare": FARE[kind],
            "interval_min": int(peek) if peek.isdigit() and int(peek) > 0 else 30,
            "kind": "regular", "route_type": kind, "stops": stops}
    return out


def download() -> tuple[list[dict], list[dict], str]:
    """(노선 행, 노선별 정류장 행, 파일 버전). API 호출 1회."""
    r = httpx.get(URL, params={"serviceKey": unquote(config.SERVICE_KEY), "format": "json"}, timeout=40)
    r.raise_for_status()
    item = r.json()["response"]["msgBody"]["baseInfoItem"]
    RAW.mkdir(exist_ok=True)
    tables = []
    for name in ("route", "routeStation"):
        d = httpx.get(item[f"{name}DownloadUrl"], timeout=180, follow_redirects=True)
        d.raise_for_status()
        (RAW / f"{name}.txt").write_bytes(d.content)
        tables.append(parse(d.content))
    return tables[0], tables[1], str(item["routeVersion"])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--server")
    a = ap.parse_args()
    if not config.SERVICE_KEY:
        print("TAGO_SERVICE_KEY 가 backend/.env 에 없습니다.")
        return 1
    try:
        route_rows, station_rows, version = download()
    except httpx.HTTPError as e:
        print(f"기반정보 받기 실패: {type(e).__name__}")   # 예외 문구에는 키가 든 주소가 있을 수 있어 종류만 출력
        return 2
    except (KeyError, ValueError) as e:
        print(f"기반정보 형식 오류: {e}")
        return 2
    routes = build_routes(route_rows, station_rows)
    old = db_snapshot("G")
    lines, _ = summarize(old, routes)
    print(f"기반정보 {version}: 파일 노선 {len(route_rows)}개 중 적재 대상 {len(routes)}개")
    print("\n[변경 요약(경기)]\n" + "\n".join(lines))
    if not routes or (len(routes) < len(old["routes"]) * (1 - MAX_SHRINK) and not a.force):
        print(f"노선이 {MAX_SHRINK:.0%} 넘게 줄어 이상 데이터로 보고 DB 를 건드리지 않았습니다(--force 로 무시).")
        return 4
    if a.dry_run:
        print("\n(--dry-run: DB 에 반영하지 않았습니다)")
        return 0
    bk = backup_db()
    print(f"DB 백업: {bk.name if bk else '없음'}")
    from app.bus.repo import import_routes, prune_routes
    from app.db import models as _m  # noqa: F401
    from app.db import session as db

    async def apply():
        await db.init_schema()
        async for s in db.get_session():
            await import_routes(s, list(routes.values()))
            await prune_routes(s, "regular", set(routes), id_prefix="G")  # 파일에서 사라진 경기 노선을 지운다
        await db.engine.dispose()
    asyncio.run(apply())
    print("DB 반영 완료")
    tag_hubs()
    VERSION.write_text(json.dumps({"updated_at": datetime.now().isoformat(timespec="seconds"), "routes": len(routes),
                                   "source_version": version}, ensure_ascii=False))
    if a.server:
        reload_server(a.server)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
