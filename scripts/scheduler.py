"""데이터 갱신을 한 달에 한 번 알아서 돌린다(서울 버스 → 경기 버스 → 지하철). 켜 둔 동안에만 동작한다.

  .venv/bin/python scripts/scheduler.py                 # 상주 실행: 매일 11:00 에 할 일이 있는지 확인
  .venv/bin/python scripts/scheduler.py --status        # 이번 달 상태만 보기(아무것도 실행하지 않음)
  .venv/bin/python scripts/scheduler.py --once          # 지금 할 일만 실행하고 종료
  옵션: --server URL(반영 후 서버 재로드)

- 매달 1일에 실행한다. 1일이 주말·공휴일이면 그 뒤 첫 평일에 한다. 주말에 받으면 서울 버스 평일 칸에 주말 시각이 들어갈 수 있어서다.
- 성공한 작업은 그 달에 다시 돌리지 않고, 실패한 작업만 다음 평일에 다시 한다. 그날 꺼져 있었으면 켠 뒤에 이어서 한다.
- 그 달 작업이 남아 있으면 켜자마자 실행한다.
- 기록: data/scheduler.log, 상태: data/scheduler_state.json
"""
import argparse
import json
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import holidays
import schedule

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
STATE = DATA / "scheduler_state.json"
LOG = DATA / "scheduler.log"
STATIONS = DATA / "subway_stations.csv"   # 없으면 지하철은 못 만들고, 버스는 거점 태깅에서 역세권이 빠진다
CHECK_AT = "11:00"
TIMEOUT_S = 3 * 60 * 60
JOBS = [  # (이름, 스크립트, 인자). 서울은 전체를 받는다(기본 실행은 오래된 노선을 60개씩만 바꾼다)
    ("seoul", "refresh_data.py", ["--full"]),
    ("gyeonggi", "refresh_gyeonggi.py", []),
    ("subway", "refresh_subway.py", []),
]
HOLIDAYS = holidays.country_holidays("KR")


def is_due(now: datetime) -> bool:
    return now.hour >= 5 and now.weekday() < 5 and now.date() not in HOLIDAYS


def load_state() -> dict[str, str]:
    """{작업 이름: 마지막으로 성공한 달 'YYYY-MM'}"""
    return json.loads(STATE.read_text()) if STATE.exists() else {}


def pending(now: datetime, state: dict[str, str]) -> list[tuple[str, str, list[str]]]:
    return [job for job in JOBS if state.get(job[0]) != f"{now:%Y-%m}"]


def log(message: str) -> None:
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S} {message}"
    print(line, flush=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def run_script(script: str, args: list[str]) -> int:
    with LOG.open("a", encoding="utf-8") as f:
        return subprocess.run([sys.executable, "-u", str(ROOT / "scripts" / script), *args],
                              cwd=ROOT, stdout=f, stderr=subprocess.STDOUT, timeout=TIMEOUT_S).returncode


def run_due(now: datetime, server: str | None = None, runner=run_script) -> None:
    if not is_due(now):
        return
    state = load_state()
    if pending(now, state) and not STATIONS.exists():
        log("data/subway_stations.csv 가 없어 갱신하지 않습니다. 파일을 넣으면 다음 확인 때 합니다.")
        return
    for name, script, args in pending(now, state):
        log(f"{name} 갱신 시작")
        try:
            code = runner(script, args + (["--server", server] if server else []))
        except (OSError, subprocess.SubprocessError) as e:
            log(f"{name} 실행 실패: {type(e).__name__}")
            continue
        if code != 0:
            log(f"{name} 갱신 실패(종료 코드 {code}). 다음 평일에 다시 합니다.")
            continue
        state[name] = f"{now:%Y-%m}"
        STATE.write_text(json.dumps(state))
        log(f"{name} 갱신 완료")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--server")
    a = ap.parse_args()
    now = datetime.now()
    if a.status:
        left = [name for name, _, _ in pending(now, load_state())]
        print(f"이번 달 남은 작업: {', '.join(left) or '없음'} / 지금 실행 조건: {'맞음' if is_due(now) else '아님'}")
        return 0
    run_due(now, a.server)
    if a.once:
        return 0
    schedule.every().day.at(CHECK_AT).do(lambda: run_due(datetime.now(), a.server))
    log(f"스케줄러 시작(매일 {CHECK_AT} 확인)")
    while True:
        schedule.run_pending()
        time.sleep(60)


if __name__ == "__main__":
    raise SystemExit(main())
