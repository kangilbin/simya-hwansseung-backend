"""지하철 실시간 도착(서울 열린데이터광장 realtimeStationArrival, 역별).

하루 1,000건 한도라서: 사용자가 보는 승차역만 부르고, 같은 역은 TTL_S 동안 나눠 쓰며, 자체 일 상한에 닿으면 부르지 않는다.
모르면(미지원 노선·상한·실패·맞는 열차 없음) None 을 돌려 호출한 쪽이 시간표 안내를 쓰게 한다.
"""
import re
import threading
import time
from datetime import datetime
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx

from app.core import config
from app.core.usage import DailyCounter

from .arrival import Arrival
from .models import BusRoute

URL = "http://swopenapi.seoul.go.kr/api/subway/{key}/json/realtimeStationArrival/0/50/{station}"
KST = ZoneInfo("Asia/Seoul")
TTL_S = 60
FAIL_TTL_S = 10
TIMEOUT_S = 2.0
STALE_S = 180        # 생성된 지 이보다 오래된 정보는 버린다
DEPARTED = "2"       # arvlCd: 이 역을 이미 출발
# 시간표의 호선 이름 → 실시간 API 의 subwayId. 없는 노선(의정부경전철·신림선)은 시간표만 쓴다.
LINE_IDS = {**{f"{n}호선": f"100{n}" for n in range(1, 10)},
            "경의선": "1063", "공항철도": "1065", "경춘선": "1067", "수인분당선": "1075", "신분당선": "1077", "서해선": "1093"}

_counter = DailyCounter(config.SUBWAY_USAGE_FILE, config.SUBWAY_DAILY_LIMIT)
_cache: dict[str, tuple[float, list[dict]]] = {}
_failed: dict[str, float] = {}
_lock = threading.Lock()   # 호출까지 잠가 동시에 같은 역을 두 번 부르지 않는다


def _base(name: str) -> str:
    """'서울역' → '서울', '공릉역(서울과학기술대)' → '공릉'."""
    n = re.sub(r"\(.*?\)", "", name).strip()
    return n[:-1] if n.endswith("역") else n


def _line(route: BusRoute) -> str:
    return route.name.split(" ")[0]


def _rows(station: str) -> list[dict] | None:
    with _lock:
        now = time.monotonic()
        hit = _cache.get(station)
        if hit and now - hit[0] < TTL_S:
            return hit[1]
        if now - _failed.get(station, -1e9) < FAIL_TTL_S or not _counter.take():
            return None
        try:
            r = httpx.get(URL.format(key=config.SEOUL_OPENAPI_KEY, station=quote(station)), timeout=TIMEOUT_S)
            r.raise_for_status()
            d = r.json()
        except (httpx.HTTPError, ValueError):
            d = {}
        status = d.get("errorMessage") or d
        rows = d.get("realtimeArrivalList")
        if rows is None and status.get("code") != "INFO-200":   # INFO-200: 데이터 없음(정상)
            _failed[station] = now
            return None
        _cache[station] = (now, rows or [])
        return rows or []


def _age_s(recptn: str, now: datetime) -> int | None:
    try:
        t = datetime.strptime(recptn[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=KST)
    except ValueError:
        return None
    return max(0, int((now - t).total_seconds()))


def subway_arrival(route: BusRoute, board_i: int, alight_i: int, routes: list[BusRoute], now: datetime | None = None) -> Arrival | None:
    """board_i 에서 alight_i 쪽으로 가는 열차의 지금 도착 정보."""
    line_id = LINE_IDS.get(_line(route))
    if not config.SEOUL_OPENAPI_KEY or line_id is None:
        return None
    board, nxt, alight = route.stops[board_i], route.stops[board_i + 1], route.stops[alight_i]
    rows = _rows(_base(board.name))
    if not rows:
        return None
    # 하차역까지 가는 열차의 행선지: 같은 호선에서 승차역 뒤에 하차역이 있는 노선들의 종착역
    dests = {_base(route.stops[-1].name)}
    for r in routes:
        if r.kind == "subway" and _line(r) == _line(route):
            ids = [s.id for s in r.stops]
            if board.id in ids and alight.id in ids[ids.index(board.id) + 1:]:
                dests.add(_base(r.stops[-1].name))
    now = now or datetime.now(KST)
    trains: list[tuple[str, int | None, str]] = []
    for x in rows:
        heading = re.search(r"- (.+?)방면", x.get("trainLineNm") or "")
        age = _age_s(x.get("recptnDt") or "", now)
        if (x.get("subwayId") != line_id or x.get("arvlCd") == DEPARTED or age is None or age > STALE_S
                or not heading or _base(heading.group(1)) != _base(nxt.name) or _base(x.get("bstatnNm") or "") not in dests):
            continue
        left = int(x.get("barvlDt") or 0) - age if str(x.get("barvlDt") or "0") != "0" else 0
        trains.append((x.get("ordkey") or "", left if left > 0 else None, x.get("arvlMsg2") or ""))
    if not trains:
        return None
    trains.sort(key=lambda t: t[0])
    sec1 = trains[0][1]
    sec2 = trains[1][1] if sec1 is not None and len(trains) > 1 else None
    return Arrival(sec1, sec2, "" if sec1 is not None else trains[0][2])
