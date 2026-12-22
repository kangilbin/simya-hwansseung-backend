"""버스 실시간 도착정보: 서울(서울특별시_버스도착정보조회)과 경기(경기도_버스도착정보 조회), 모두 공공데이터포털 키 하나로 쓴다.

서울: 정류소 ID(stId)·노선 ID(busRouteId)가 우리 DB 의 서울 ID 와 같다. 경기: DB 의 `G` + 경기 stationId·routeId 이다.
같은 정류소는 짧게 캐시하고(동시 요청 한도 보호), 실패·지연이면 None 을 돌려 호출한 쪽이 배차 간격 안내로 대신하게 한다.
"""
import threading
import time
from dataclasses import dataclass
from urllib.parse import unquote

import httpx

from app.core import config

URL = "http://ws.bus.go.kr/api/rest/arrive/getLowArrInfoByStId"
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


def _fetch(stop_id: str) -> dict[str, Arrival] | None:
    key = unquote(config.SERVICE_KEY)   # data.go.kr 키 하나로 서울·경기 도착정보를 모두 조회한다
    if not key:
        return None
    if stop_id.startswith("G"):
        return _fetch_gg(stop_id, key)
    try:
        r = httpx.get(URL, params={"serviceKey": key, "stId": stop_id, "resultType": "json"}, timeout=TIMEOUT_S)
        r.raise_for_status()
        items = (r.json().get("msgBody") or {}).get("itemList") or []
    except (httpx.HTTPError, ValueError):
        return None
    out: dict[str, Arrival] = {}
    for i in items:
        s1 = _secs(i.get("exps1"))
        out[str(i.get("busRouteId"))] = Arrival(s1, _secs(i.get("exps2")) if s1 else None, "" if s1 else (i.get("arrmsg1") or ""))
    return out


def arrival_at(stop_id: str, route_id: str) -> Arrival | None:
    """이 정류소에서 이 노선의 지금 도착 정보. 모르면 None."""
    now = time.monotonic()
    with _lock:
        hit = _cache.get(stop_id)
    if hit and now - hit[0] < TTL_S:
        return hit[1].get(route_id)
    if now - _failed.get(stop_id, -1e9) < FAIL_TTL_S:
        return hit[1].get(route_id) if hit and now - hit[0] < TTL_S * 3 else None
    data = _fetch(stop_id)
    if data is None:
        with _lock:
            _failed[stop_id] = now
        return hit[1].get(route_id) if hit and now - hit[0] < TTL_S * 3 else None   # 잠깐의 실패면 직전 값을 쓴다
    with _lock:
        if len(_cache) >= CACHE_MAX:
            _cache.clear()
        _cache[stop_id] = (now, data)
    return data.get(route_id)
