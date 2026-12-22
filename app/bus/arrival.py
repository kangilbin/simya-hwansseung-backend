"""서울 버스 실시간 도착정보(서울특별시_버스도착정보조회, 공공데이터포털 키).

정류소 ID(stId)는 우리 DB 의 서울 정류장 ID 와 같고, 노선 ID(busRouteId)도 같다.
같은 정류소는 짧게 캐시하고(동시 요청 한도 보호), 실패·지연이면 None 을 돌려 호출한 쪽이 배차 간격 안내로 대신하게 한다.
"""
import threading
import time
from dataclasses import dataclass
from urllib.parse import unquote

import httpx

from app.core import config

URL = "http://ws.bus.go.kr/api/rest/arrive/getLowArrInfoByStId"
TTL_S = 20
TIMEOUT_S = 2.0
CACHE_MAX = 500


@dataclass(frozen=True)
class Arrival:
    sec1: int | None   # 첫 번째 버스 도착까지 초. 운행종료·출발대기면 None
    sec2: int | None
    note: str          # sec1 이 None 일 때의 안내("운행종료" 등)


_cache: dict[str, tuple[float, dict[str, Arrival]]] = {}
_lock = threading.Lock()


def _secs(sec: str | None) -> int | None:
    try:
        s = int(sec or 0)
    except ValueError:
        return None
    return s if s > 0 else None


def _fetch(stop_id: str) -> dict[str, Arrival] | None:
    key = unquote(config.ARRIVAL_KEY)
    if not key:
        return None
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
    data = _fetch(stop_id)
    if data is None:
        return hit[1].get(route_id) if hit and now - hit[0] < TTL_S * 3 else None   # 잠깐의 실패면 직전 값을 쓴다
    with _lock:
        if len(_cache) >= CACHE_MAX:
            _cache.clear()
        _cache[stop_id] = (now, data)
    return data.get(route_id)
