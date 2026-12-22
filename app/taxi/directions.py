"""택시 구간의 실제 자동차 도로 거리·경로를 네이버 길찾기(Directions 5)로 받는다.

무료 이용량(월 60,000건)을 지키려고: ① 같은 구간은 캐시 ② 월 사용량을 세어 자체 상한 ③ 실패·한도 초과면 None.
None 이면 호출한 쪽이 직선 기반 추정값을 그대로 쓴다(앱이 멈추지 않는다).
"""
import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import httpx

from app.core import config
from app.core.usage import MonthlyCounter

URL = "https://maps.apigw.ntruss.com/map-direction/v1/driving"
CACHE_SIZE = 5000
MAX_PATH_POINTS = 80   # 지도에 그릴 점 수(응답이 수백 개라 줄인다)


@dataclass(frozen=True)
class Road:
    distance_m: int
    duration_s: int
    path: tuple[tuple[float, float], ...]   # (lat, lng)


class Directions(Protocol):
    def road(self, a_lat: float, a_lng: float, b_lat: float, b_lng: float) -> Road | None: ...


def _decimate(points: list[tuple[float, float]], limit: int = MAX_PATH_POINTS) -> tuple[tuple[float, float], ...]:
    if len(points) <= limit:
        return tuple(points)
    step = (len(points) - 1) / (limit - 1)
    return tuple(points[round(i * step)] for i in range(limit))


class NaverDirections:
    def __init__(self, client_id: str, secret: str, monthly_limit: int, usage_file: Path, timeout: float = 4.0):
        self._headers = {"X-NCP-APIGW-API-KEY-ID": client_id, "X-NCP-APIGW-API-KEY": secret}
        self._counter = MonthlyCounter(usage_file, monthly_limit)
        self._timeout = timeout
        self._cache: OrderedDict[tuple, Road] = OrderedDict()
        self._lock = threading.Lock()

    def road(self, a_lat: float, a_lng: float, b_lat: float, b_lng: float) -> Road | None: ...


def _decimate(points: list[tuple[float, float]], limit: int = MAX_PATH_POINTS) -> tuple[tuple[float, float], ...]:
    if len(points) <= limit:
        return tuple(points)
    step = (len(points) - 1) / (limit - 1)
    return tuple(points[round(i * step)] for i in range(limit))


class NaverDirections:
    def __init__(self, client_id: str, secret: str, monthly_limit: int, usage_file: Path, timeout: float = 4.0):
        self._headers = {"X-NCP-APIGW-API-KEY-ID": client_id, "X-NCP-APIGW-API-KEY": secret}
        self._counter = MonthlyCounter(usage_file, monthly_limit)
        self._timeout = timeout
        self._cache: OrderedDict[tuple, Road] = OrderedDict()
        self._lock = threading.Lock()

    # --- 월 사용량(재시작해도 이어지도록 파일에 저장) ---
    def _month(self) -> str:
        return datetime.now().strftime("%Y-%m")

    def _used(self) -> int:
        try:
            d = json.loads(self._usage_file.read_text())
        except (OSError, ValueError):
            return 0
        return d.get("count", 0) if d.get("month") == self._month() else 0

    def _count_call(self) -> bool:
        """호출 1회를 센다. 상한에 닿았으면 False(호출하지 않는다)."""
        with self._lock:
            used = self._used()
            if used >= self._limit:
                return False
            try:
                self._usage_file.write_text(json.dumps({"month": self._month(), "count": used + 1}))
            except OSError:
                pass
            return True

    def road(self, a_lat: float, a_lng: float, b_lat: float, b_lng: float) -> Road | None:
        key = (round(a_lat, 4), round(a_lng, 4), round(b_lat, 4), round(b_lng, 4))  # 약 10m 단위로 같은 곳이면 재사용
        with self._lock:
            hit = self._cache.get(key)
            if hit is not None:
                self._cache.move_to_end(key)
                return hit
        if not self._counter.take():
            return None
        try:
            r = httpx.get(
                URL,
                params={"start": f"{a_lng},{a_lat}", "goal": f"{b_lng},{b_lat}", "option": "traoptimal"},
                headers=self._headers,
                timeout=self._timeout,
            )
            j = r.json()
            if r.status_code != 200 or j.get("code") != 0:
                return None
            leg = j["route"]["traoptimal"][0]
            road = Road(
                distance_m=int(leg["summary"]["distance"]),
                duration_s=int(leg["summary"]["duration"]) // 1000,
                path=_decimate([(p[1], p[0]) for p in leg["path"]]),   # 응답은 [경도, 위도]
            )
        except (httpx.HTTPError, ValueError, KeyError, IndexError):
            return None
        with self._lock:
            self._cache[key] = road
            if len(self._cache) > CACHE_SIZE:
                self._cache.popitem(last=False)
        return road


_default: Directions | None = None


def get_directions() -> Directions | None:
    """키가 있을 때만 길찾기를 쓴다(없으면 None → 추정값만)."""
    global _default
    if _default is None and config.NAVER_MAPS_CLIENT_ID and config.NAVER_MAPS_CLIENT_SECRET:
        _default = NaverDirections(
            config.NAVER_MAPS_CLIENT_ID, config.NAVER_MAPS_CLIENT_SECRET,
            config.DIRECTIONS_MONTHLY_LIMIT, config.DIRECTIONS_USAGE_FILE,
        )
    return _default
