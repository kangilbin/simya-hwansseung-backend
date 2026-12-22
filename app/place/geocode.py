"""주소(도로명·지번) → 좌표. 네이버 클라우드 Maps Geocoding(지금 쓰는 Maps 키 그대로).
장소·건물 이름은 지역 검색(naver_local)이 맡고, 이 모듈은 주소 입력을 맡는다.
무료 이용량(월 3,000,000건, 대표 계정 기준)을 지키려고: ① 같은 검색어는 캐시 ② 월 사용량 자체 상한 ③ 실패·한도 초과면 빈 목록."""
import asyncio
from collections import OrderedDict

import httpx

from app.core import config
from app.core.usage import MonthlyCounter

from .schemas import PlaceHit

URL = "https://maps.apigw.ntruss.com/map-geocode/v2/geocode"
CACHE_SIZE = 2000
MAX_RESULTS = 5
LAT_RANGE = (36.9, 38.3)  # 서비스 지역(서울·경기)을 거칠게 감싼 범위. 밖의 결과는 버린다.
LNG_RANGE = (126.3, 127.9)


def _parse(body: dict) -> list[PlaceHit]:
    out: list[PlaceHit] = []
    for a in body.get("addresses") or []:
        lat, lng = float(a["y"]), float(a["x"])   # x=경도, y=위도
        if not (LAT_RANGE[0] <= lat <= LAT_RANGE[1] and LNG_RANGE[0] <= lng <= LNG_RANGE[1]):
            continue
        road, jibun = (a.get("roadAddress") or "").strip(), (a.get("jibunAddress") or "").strip()
        name = road or jibun
        if not name:
            continue
        out.append(PlaceHit(name=name, address=jibun if road and jibun != road else "", lat=lat, lng=lng, source="address"))
    return out[:MAX_RESULTS]


class NaverGeocoder:
    def __init__(self, client_id: str, secret: str, counter: MonthlyCounter, timeout: float = 4.0):
        self._headers = {"X-NCP-APIGW-API-KEY-ID": client_id, "X-NCP-APIGW-API-KEY": secret, "Accept": "application/json"}
        self._counter = counter
        self._timeout = timeout
        self._cache: OrderedDict[str, list[PlaceHit]] = OrderedDict()
        self._lock = asyncio.Lock()

    async def search(self, q: str, client: httpx.AsyncClient) -> list[PlaceHit]:
        q = q.strip()
        async with self._lock:
            hit = self._cache.get(q)
            if hit is not None:
                self._cache.move_to_end(q)
                return hit
        if not self._counter.take():
            return []
        try:
            r = await client.get(URL, params={"query": q}, headers=self._headers, timeout=self._timeout)
            if r.status_code != 200:
                return []
            out = _parse(r.json())
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            return []
        async with self._lock:
            self._cache[q] = out
            if len(self._cache) > CACHE_SIZE:
                self._cache.popitem(last=False)
        return out


_default: NaverGeocoder | None = None


def get_geocoder() -> NaverGeocoder | None:
    """Maps 키가 있을 때만 쓴다(없으면 None)."""
    global _default
    if _default is None and config.NAVER_MAPS_CLIENT_ID and config.NAVER_MAPS_CLIENT_SECRET:
        _default = NaverGeocoder(
            config.NAVER_MAPS_CLIENT_ID, config.NAVER_MAPS_CLIENT_SECRET,
            MonthlyCounter(config.GEOCODE_USAGE_FILE, config.GEOCODE_MONTHLY_LIMIT),
        )
    return _default
