"""서울 버스의 토·일·공휴일 첫차·막차를 '그날' 조회해 저장한다. 평일 값은 건드리지 않는다.

  .venv/bin/python scripts/refresh_seoul_weekend.py           # 확인: 몇 노선만 조회해 저장된 평일 값과 비교(DB 변경 없음)
  .venv/bin/python scripts/refresh_seoul_weekend.py --apply   # 전체 조회 → DB 백업 → 오늘 요일 칸(sat|sun|hol)에 저장
  옵션: --sample N(확인할 노선 수, 기본 5)  --full(최근에 받은 노선도 다시)  --server URL(저장 후 서버 재로드)

- 서울시 API 는 요일을 지정할 수 없어 '조회한 날의 시각'을 준다고 보고 만든 것이다. 먼저 확인 모드로 값이 다른지 본다.
- 노선당 1회 호출(getArrInfoByRouteAll), 전체 약 721회. 기능당 하루 1,000회이고 실시간 도착 조회와 한도를 같이 쓸 수 있다.
- 중간에 멈추면 다시 실행해 이어받는다(6일 안에 받은 노선은 건너뜀, data/seoul_weekend_state.json).
"""
import argparse
import json
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import httpx
from sqlalchemy import Connection, text

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from app.bus import seoul_api  # noqa: E402
from app.bus.models import service_window  # noqa: E402
from app.core import config  # noqa: E402
from app.route.search_night_route import service_day  # noqa: E402
from incremental import load_state, save_state  # noqa: E402
from refresh_data import DATA, ERROR_STREAK_LIMIT, reload_server, run_db, write_backup  # noqa: E402

STATE = DATA / "seoul_weekend_state.json"
DAY_NAME = {"weekday": "평일", "sat": "토요일", "sun": "일요일", "hol": "공휴일"}
FRESH_DAYS = 6
NOISE_MIN = 5  # 같은 평일끼리도 1분쯤 흔들린다(2026-12-29 확인). 이 분 이하 차이는 같다고 본다


def differs(a: int | None, b: int | None) -> bool:
    if a is None or b is None:
        return a != b
    gap = abs(a - b)
    return min(gap, 1440 - gap) > NOISE_MIN


def seoul_route_ids(con: Connection) -> list[tuple[str, str]]:
    return [tuple(r) for r in con.execute(text("select id, name from bus_routes where id not like 'G%' and id not like 'S%' order by id"))]


def match_times(con: Connection, route_id: str, times: dict[int, tuple[int, int, str]]) -> list[tuple]:
    """DB 정류장과 API 시각을 순번으로 맞춘다. [(seq, 평일첫차, 평일막차, 그날첫차, 그날막차)]. 정류소명이 다르면 뺀다."""
    rows = con.execute(text("select rs.seq, s.name, rs.first_min, rs.last_min from bus_route_stops rs "
                       "join bus_stops s on s.id = rs.stop_id where rs.route_id = :r"), {"r": route_id}).all()
    out = []
    for seq, name, first, last in rows:
        t = times.get(seq)
        if t and (not t[2] or t[2] == name):
            out.append((seq, first, last, t[0], t[1]))
    return out


def save_day(con: Connection, route_id: str, day: str, matched: list[tuple]) -> None:
    """day 칸만 바꿔 넣고, 노선 운행창을 평일+요일 값 전체로 다시 계산한다."""
    for seq, _, _, first, last in matched:
        raw = con.execute(text("select day_windows from bus_route_stops where route_id=:r and seq=:s"), {"r": route_id, "s": seq}).scalar_one()
        windows = json.loads(raw) if raw else {}
        windows[day] = [first, last]
        con.execute(text("update bus_route_stops set day_windows=:w where route_id=:r and seq=:s"), {"w": json.dumps(windows), "r": route_id, "s": seq})
    times = []
    for first, last, raw in con.execute(text("select first_min, last_min, day_windows from bus_route_stops where route_id=:r"), {"r": route_id}):
        if first is not None and last is not None:
            times.append((first, last))
        times += [tuple(w) for w in json.loads(raw or "{}").values()]
    if win := service_window(times):
        con.execute(text("update bus_routes set service_start_min=:a, service_end_min=:b where id=:r"), {"a": win[0], "b": win[1], "r": route_id})


def check(c: httpx.Client, con: Connection, day: str, sample: int) -> int:
    routes = seoul_route_ids(con)
    picked = routes[:: max(1, len(routes) // sample)][:sample]
    total = diff = last_diff = 0
    for rid, name in picked:
        matched = match_times(con, rid, seoul_api.stop_times(c, rid))
        changed = [m for m in matched if differs(m[1], m[3]) or differs(m[2], m[4])]
        total, diff = total + len(matched), diff + len(changed)
        last_diff += sum(differs(m[2], m[4]) for m in matched)
        line = f"  {name}: 비교 {len(matched)}곳 중 다름 {len(changed)}곳"
        if changed:
            _, f0, l0, f1, l1 = changed[0]
            hm = lambda m: "--:--" if m is None else f"{m // 60:02d}:{m % 60:02d}"  # noqa: E731
            line += f" (예: 평일 {hm(f0)}~{hm(l0)} → 오늘 {hm(f1)}~{hm(l1)})"
        print(line)
    print(f"\n{DAY_NAME[day]} 조회 결과: 정류장 {total}곳 중 {diff}곳이 저장된 평일 값과 {NOISE_MIN}분 넘게 다릅니다. 그중 막차가 다른 곳은 {last_diff}곳입니다.")
    print("기준: 2026-12-29(화)에 조회했을 때 평일끼리도 370곳 중 77곳(막차는 5곳)이 달랐습니다. 막차 차이가 이보다 뚜렷이 많아야 요일 차이입니다.")
    if day != "weekday":
        print("평일 때보다 뚜렷이 많이 다르면 --apply 로 저장하세요. 비슷하면 받을 필요가 없습니다." if total else "비교할 값이 없었습니다.")
    return 0


def apply(c: httpx.Client, con: Connection, day: str, now: datetime, full: bool) -> int:
    state = load_state(STATE)
    done = state.setdefault(day, {})
    cutoff = (now - timedelta(days=FRESH_DAYS)).isoformat()
    todo = [(rid, name) for rid, name in seoul_route_ids(con) if full or done.get(rid, "") < cutoff]
    print(f"{DAY_NAME[day]} 값을 받을 노선 {len(todo)}개(호출 {len(todo)}회)")
    if not todo:
        return 0
    bk = write_backup(con)
    print(f"DB 백업: {bk.name if bk else '없음'}")
    errs = saved = 0
    finished = True
    for n, (rid, name) in enumerate(todo, 1):
        try:
            matched = match_times(con, rid, seoul_api.stop_times(c, rid))
        except (seoul_api.SeoulApiError, httpx.HTTPError) as e:
            errs += 1
            print(f"  ! {name}: {type(e).__name__}")  # 예외 문구에는 키가 든 주소가 있을 수 있어 종류만 출력
            if errs >= ERROR_STREAK_LIMIT:
                print("연속 실패 → 호출 한도·장애로 보고 멈춥니다. 다시 실행하면 이어받습니다.")
                finished = False
                break
            continue
        errs = 0
        if matched:
            save_day(con, rid, day, matched)
            saved += 1
        done[rid] = now.isoformat()
        con.commit()
        save_state(STATE, state)
        if n % 50 == 0:
            print(f"  {n}/{len(todo)}")
        time.sleep(0.15)
    print(f"저장한 노선 {saved}개")
    return 0 if finished else 3


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--sample", type=int, default=5)
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--server")
    a = ap.parse_args()
    if not config.SERVICE_KEY:
        print("TAGO_SERVICE_KEY 가 backend/.env 에 없습니다.")
        return 1
    now = datetime.now()
    if now.hour < 5:
        print("새벽에는 어느 날의 시각이 올지 알 수 없습니다. 05시 이후에 실행하세요.")
        return 1
    day = service_day(now)
    if a.apply and day == "weekday":
        print("오늘은 평일이라 저장하지 않습니다. 토요일·일요일·공휴일에 실행하세요.")
        return 1
    try:
        with httpx.Client() as c:
            code = run_db(lambda con: apply(c, con, day, now, a.full) if a.apply else check(c, con, day, max(1, a.sample)))
    except (seoul_api.SeoulApiError, httpx.HTTPError) as e:
        print(f"호출 실패: {type(e).__name__}")
        return 2
    if a.apply and a.server:
        reload_server(a.server)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
