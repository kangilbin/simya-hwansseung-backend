"""월 1회 데이터 갱신(서울 버스 → 경기 버스 → 지하철). MONTHLY_REFRESH=1 이면 API 서버 안에서 함께 돈다.

- 매달 1일 11:00 에 시작한다. 1일이 주말·공휴일이면 그 뒤 첫 평일이다. 주말에 받으면 서울 버스 평일 칸에 주말 시각이 들어갈 수 있어서다.
- 서버를 켜거나 재시작했다고 바로 돌지 않는다. 시작일 11:00 에 꺼져 있었으면 다음 달에 한다.
- 시작한 달에 실패하거나 중단된 작업만 다음 평일 11:00 에 다시 한다. 성공한 작업은 그 달에 다시 돌리지 않는다.
- 갱신은 별도 프로세스로 돌려 그동안에도 API 가 응답한다. 끝나면 새 노선을 메모리에 올린다.
- 기록: data/scheduler.log, 상태: data/scheduler_state.json
API 서버를 여러 개로 늘리면 한 곳에서만 켠다.
"""
import asyncio
import json
import subprocess
import sys
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import holidays
import schedule
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.bus.provider import StaticBusProvider, set_provider
from app.bus.repo import load_routes
from app.core import config
from app.route.search_night_route import clear_hub_cache

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
STATE = DATA / "scheduler_state.json"
LOG = DATA / "scheduler.log"
STATIONS = DATA / "subway_stations.csv"   # 없으면 지하철은 못 만들고, 버스는 거점 태깅에서 역세권이 빠진다
RUN_AT = "11:00"
TIMEOUT_S = 3 * 60 * 60
JOBS = [  # (이름, 스크립트, 인자). 서울은 전체를 받는다(기본 실행은 오래된 노선을 60개씩만 바꾼다)
    ("seoul", "refresh_data.py", ["--full"]),
    ("gyeonggi", "refresh_gyeonggi.py", []),
    ("subway", "refresh_subway.py", []),
]
HOLIDAYS = holidays.country_holidays("KR")
_stop = threading.Event()


def is_workday(d: date) -> bool:
    return d.weekday() < 5 and d not in HOLIDAYS


def start_day(year: int, month: int) -> date:
    d = date(year, month, 1)
    while not is_workday(d):
        d += timedelta(days=1)
    return d


def load_state() -> dict[str, str]:
    """{작업 이름: 마지막으로 성공한 달 'YYYY-MM', "started": 마지막으로 시작한 달}"""
    return json.loads(STATE.read_text()) if STATE.exists() else {}


def pending(today: date, state: dict[str, str]) -> list[tuple[str, str, list[str]]]:
    month = f"{today:%Y-%m}"
    if today != start_day(today.year, today.month) and not (state.get("started") == month and is_workday(today)):
        return []
    return [job for job in JOBS if state.get(job[0]) != month]


def log(message: str) -> None:
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S} {message}"
    print(line, flush=True)
    DATA.mkdir(exist_ok=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def run_script(script: str, args: list[str]) -> int:
    """끝날 때까지 기다린다. 서버가 꺼지면 같이 멈춘다."""
    with LOG.open("a", encoding="utf-8") as f:
        p = subprocess.Popen([sys.executable, "-u", str(ROOT / "scripts" / script), *args], cwd=ROOT, stdout=f, stderr=subprocess.STDOUT)
        deadline = time.monotonic() + TIMEOUT_S
        while p.poll() is None:
            if _stop.wait(1) or time.monotonic() > deadline:
                p.terminate()
                p.wait()
                return -1
        return p.returncode


def reload_routes() -> None:
    """DB 의 새 노선을 메모리에 올린다. API 의 이벤트 루프를 막지 않게 이 스레드에서 따로 연결해 읽는다."""
    async def load():
        engine = create_async_engine(config.DATABASE_URL, poolclass=NullPool)
        try:
            async with AsyncSession(engine) as s:
                return await load_routes(s)
        finally:
            await engine.dispose()

    if routes := asyncio.run(load()):
        set_provider(StaticBusProvider(routes))
        clear_hub_cache()
        log(f"새 데이터 적용: 노선 {len(routes)}개")


def run_due(today: date, runner=run_script, reload=reload_routes) -> None:
    state = load_state()
    jobs = pending(today, state)
    if not jobs:
        return
    state["started"] = f"{today:%Y-%m}"
    STATE.write_text(json.dumps(state))
    if not STATIONS.exists():
        log("data/subway_stations.csv 가 없어 갱신하지 않습니다. 파일을 넣으면 다음 평일에 합니다.")
        return
    for name, script, args in jobs:
        log(f"{name} 갱신 시작")
        code = runner(script, args)
        if _stop.is_set():
            log(f"{name} 갱신 중단(서버 종료). 다음 평일에 다시 합니다.")
            return
        if code != 0:
            log(f"{name} 갱신 실패(종료 코드 {code}). 다음 평일에 다시 합니다.")
            continue
        state[name] = f"{today:%Y-%m}"
        STATE.write_text(json.dumps(state))
        log(f"{name} 갱신 완료")
    reload()   # 일부만 받고 실패한 작업도 받은 만큼은 DB 에 반영돼 있다


def _check() -> None:
    try:
        run_due(date.today())
    except Exception as e:   # 한 번의 오류로 다음 달 배치까지 멈추지 않게 한다
        log(f"배치 오류: {type(e).__name__}")


def _loop() -> None:
    timer = schedule.Scheduler()
    timer.every().day.at(RUN_AT).do(_check)
    while not _stop.wait(30):
        timer.run_pending()


def start() -> threading.Thread | None:
    if not config.MONTHLY_REFRESH:
        return None
    _stop.clear()
    log(f"월간 배치 켜짐(매달 1일, 휴일이면 다음 평일 {RUN_AT})"
        + ("" if STATIONS.exists() else ". 주의: data/subway_stations.csv 가 없으면 갱신하지 않습니다"))
    t = threading.Thread(target=_loop, name="monthly-refresh", daemon=True)
    t.start()
    return t


def stop(t: threading.Thread | None) -> None:
    if t is not None:
        _stop.set()
        t.join(timeout=8)   # 도커가 강제 종료하기(10초) 전에 갱신 프로세스를 정리한다
