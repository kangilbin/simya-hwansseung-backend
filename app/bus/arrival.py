"""버스 실시간 도착정보: 서울(서울특별시_버스도착정보조회)과 경기(경기도_버스도착정보 조회), 모두 공공데이터포털 키 하나로 쓴다.

서울: 정류소 ID(stId)·노선 ID(busRouteId)가 우리 DB 의 서울 ID 와 같다. 경기: DB 의 `G` + 경기 stationId·routeId 이다.
서울은 노선 단위(getArrInfoByRouteAll)로 부른다. 정류소 단위의 getLowArrInfoByStId 는 저상버스만 알려 주기 때문이다.
이 응답에는 정류소별 그날 첫차·막차도 있어, 운행일 단위로 저장해 두고 경로 탐색에서 확인용으로 쓴다(stop_window).
서울은 노선, 경기는 정류소 단위로 짧게 캐시하고(동시 요청 한도 보호), 실패·지연이면 None 을 돌려 호출한 쪽이 배차 간격 안내로 대신하게 한다.
"""
import json
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import unquote
from zoneinfo import ZoneInfo

import httpx

from app.core import config

URL = "http://ws.bus.go.kr/api/rest/arrive/getArrInfoByRouteAll"
KST = ZoneInfo("Asia/Seoul")
GG_URL = "https://apis.data.go.kr/6410000/busarrivalservice/v2/getBusArrivalListv2"
# 경기 응답의 flag: STOP=운행종료, WAIT=회차지 대기
GG_NOTE = {"STOP": "운행종료", "WAIT": "회차지 대기"}
TTL_S = 20
TIMEOUT_S = 2.0
CACHE_MAX = 500


@dataclass(frozen=True)
class Arrival:
    sec1: int | None   # 첫 번째 버스 도착까지 초. 운행종료·출발대기면 None
    sec2: int | None
    note: str          # sec1 이 None 일 때의 안내("운행종료" 등)


FAIL_TTL_S = 5   # 호출이 실패한 정류소는 잠깐 다시 부르지 않는다(검색이 구간마다 2초씩 늦어지지 않게)
_cache: dict[str, tuple[float, dict[str, Arrival]]] = {}
_failed: dict[str, float] = {}
_lock = threading.Lock()


def _secs(sec: str | None) -> int | None:
    try:
        s = int(sec or 0)
    except ValueError:
        return None
    return s if s > 0 else None


def _fetch_gg(stop_id: str, key: str) -> dict[str, Arrival] | None:
    """경기 정류소(`G`+stationId) 한 곳의 모든 노선 도착. 결과 키는 DB 의 노선 ID(`G`+routeId)."""
    try:
        r = httpx.get(GG_URL, params={"serviceKey": key, "stationId": stop_id[1:], "format": "json"}, timeout=TIMEOUT_S)
        r.raise_for_status()
        items = ((r.json().get("response") or {}).get("msgBody") or {}).get("busArrivalList") or []
    except (httpx.HTTPError, ValueError):
        return None
    out: dict[str, Arrival] = {}
    for i in items if isinstance(items, list) else [items]:
        s1 = _secs(str(i.get("predictTimeSec1") or 0)) or (_secs(str(int(i.get("predictTime1") or 0) * 60)))
        s2 = _secs(str(i.get("predictTimeSec2") or 0)) or (_secs(str(int(i.get("predictTime2") or 0) * 60)))
        out[f"G{i.get('routeId')}"] = Arrival(s1, s2 if s1 else None, "" if s1 else GG_NOTE.get(str(i.get("flag")), ""))
    return out


def service_date(at: datetime) -> str:
    """운행일. 새벽 0~4시는 전날 운행의 연장이다."""
    at = at.astimezone(KST) if at.tzinfo else at
    return (at - timedelta(days=1) if at.hour < 4 else at).date().isoformat()


def _hm(tm: str | None) -> int | None:
    """'20261230003400' → 34 (자정 기준 분)."""
    t = (tm or "").strip()
    return int(t[8:10]) * 60 + int(t[10:12]) if len(t) >= 12 and t.isdigit() else None


_windows: dict = {}   # {"date": 운행일, "routes": {노선id: {정류소id: [첫차, 막차]}}}


def _day_windows() -> dict[str, dict[str, list[int]]]:
    """오늘 운행일에 조회해 둔 첫차·막차. 날짜가 바뀌면 비운다(_lock 을 잡고 부른다)."""
    today = service_date(datetime.now(KST))
    if not _windows:
        try:
            _windows.update(json.loads(config.SEOUL_TIMES_FILE.read_text()))
        except (OSError, ValueError):
            pass
    if _windows.get("date") != today:
        _windows.clear()
        _windows.update(date=today, routes={})
    return _windows["routes"]


def _remember(route_id: str, windows: dict[str, list[int]]) -> None:
    if not windows:
        return
    with _lock:
        _day_windows().setdefault(route_id, windows)   # 그날 처음 받은 값을 유지한다(조회할 때마다 조금씩 달라진다)
        try:
            config.SEOUL_TIMES_FILE.write_text(json.dumps(_windows))
        except OSError:
            pass   # 저장에 실패해도 메모리 값으로 동작한다


def _fetch_seoul(route_id: str, key: str) -> dict[str, Arrival] | None:
    """서울 노선 하나의 모든 정류소 도착. 결과 키는 정류소 ID."""
    try:
        r = httpx.get(URL, params={"serviceKey": key, "busRouteId": route_id, "resultType": "json"}, timeout=TIMEOUT_S)
        r.raise_for_status()
        body = r.json()
    except (httpx.HTTPError, ValueError):
        return None
    if (body.get("msgHeader") or {}).get("headerCd") not in (None, "0", "4"):   # 4=결과 없음. 그 밖(한도 초과 등)은 실패
        return None
    out: dict[str, Arrival] = {}
    windows: dict[str, list[int]] = {}
    for i in (body.get("msgBody") or {}).get("itemList") or []:
        stop_id = str(i.get("stId"))
        s1 = _secs(i.get("exps1"))
        out.setdefault(stop_id, Arrival(s1, _secs(i.get("exps2")) if s1 else None, "" if s1 else (i.get("arrmsg1") or "")))
        first, last = _hm(i.get("firstTm")), _hm(i.get("lastTm"))
        if first is not None and last is not None:
            windows.setdefault(stop_id, [first, last])
    _remember(route_id, windows)
    return out


def _load(cache_key: str) -> dict | None:
    """cache_key: 경기는 정류소 ID, 서울은 노선 ID. 캐시가 있으면 그대로, 실패하면 직전 값(없으면 None)."""
    now = time.monotonic()
    with _lock:
        hit = _cache.get(cache_key)
    if hit and now - hit[0] < TTL_S:
        return hit[1]
    stale = hit[1] if hit and now - hit[0] < TTL_S * 3 else None   # 잠깐의 실패면 직전 값을 쓴다
    if now - _failed.get(cache_key, -1e9) < FAIL_TTL_S:
        return stale
    key = unquote(config.SERVICE_KEY)   # data.go.kr 키 하나로 서울·경기 도착정보를 모두 조회한다
    if not key:
        return None
    data = _fetch_gg(cache_key, key) if cache_key.startswith("G") else _fetch_seoul(cache_key, key)
    if data is None:
        with _lock:
            _failed[cache_key] = now
        return stale
    with _lock:
        if len(_cache) >= CACHE_MAX:
            _cache.clear()
        _cache[cache_key] = (now, data)
    return data


def arrival_at(stop_id: str, route_id: str) -> Arrival | None:
    """이 정류소에서 이 노선의 지금 도착 정보. 모르면 None."""
    gg = stop_id.startswith("G")
    data = _load(stop_id if gg else route_id)
    return None if data is None else data.get(route_id if gg else stop_id)


def cached_window(route_id: str, stop_id: str, at: datetime) -> tuple[int, int] | None:
    """이미 조회해 둔 그날의 (첫차, 막차). API 를 부르지 않는다. at 이 오늘 운행일이 아니면 None.
    첫차=막차로 온 값은 믿지 않는다(DB 값을 쓴다)."""
    if route_id.startswith(("G", "S")):
        return None
    with _lock:
        routes = _day_windows()
        w = routes.get(route_id, {}).get(stop_id) if service_date(at) == _windows["date"] else None
    return (w[0], w[1]) if w and w[0] != w[1] else None


def stop_window(route_id: str, stop_id: str, at: datetime) -> tuple[int, int] | None:
    """서울 버스의 그날 (첫차, 막차). 오늘 받아 둔 것이 없으면 조회한다. 모르면 None."""
    if route_id.startswith(("G", "S")) or service_date(at) != service_date(datetime.now(KST)):
        return None
    with _lock:
        known = route_id in _day_windows()
    if not known:
        _load(route_id)
    return cached_window(route_id, stop_id, at)
