"""장소·건물·업체 이름과 주소 검색. 네이버 API HUB 지역 검색.
비용(무료는 한시적, 이후 종량제)을 지키려고: ① 같은 검색어는 캐시 ② 월 사용량 자체 상한 ③ 실패·한도 초과면 빈 목록(앱은 다른 결과로 계속 동작).
응답 좌표(mapx=경도, mapy=위도, WGS84)가 도(度) 단위 소수인지 1e7 배 정수인지 문서에 없어서 둘 다 받아 준다."""
import asyncio
import html
import re
from collections import OrderedDict

import httpx

from app.core import config
from app.core.usage import MonthlyCounter

from .schemas import PlaceHit

URL = "https://naverapihub.apigw.ntruss.com/search/v1/local"
CACHE_SIZE = 2000
MAX_RESULTS = 5          # display 상한이 5
LAT_RANGE = (36.9, 38.3)  # 서비스 지역(서울·경기)을 거칠게 감싼 범위. 밖의 결과는 버린다.
LNG_RANGE = (126.3, 127.9)
_TAG = re.compile(r"<[^>]+>")
# 목적지로 자주 찾는 분류(아파트·교통·공공시설·교육)를 가게·관리사무소보다 앞에 둔다. 같은 분류끼리는 네이버 순서 그대로.
_PREFER = ("주택", "교통", "공공", "교육")


def _coord(v: str) -> float:
    x = float(v)
    return x / 1e7 if abs(x) > 1000 else x


def _parse(body: dict) -> list[PlaceHit]:
    out: list[tuple[int, PlaceHit]] = []
    for it in body.get("items") or []:
        name = html.unescape(_TAG.sub("", it.get("title") or "")).strip()
        if not name:
            continue
        lat, lng = _coord(it["mapy"]), _coord(it["mapx"])
        if not (LAT_RANGE[0] <= lat <= LAT_RANGE[1] and LNG_RANGE[0] <= lng <= LNG_RANGE[1]):
            continue
        addr = (it.get("roadAddress") or it.get("address") or "").strip()
        out.append((0 if (it.get("category") or "").startswith(_PREFER) else 1, PlaceHit(name=name, address=addr, lat=lat, lng=lng, source="naver")))
    out.sort(key=lambda x: x[0])
    return [h for _, h in out][:MAX_RESULTS]


class NaverLocalSearch:
    def __init__(self, client_id: str, secret: str, counter: MonthlyCounter, timeout: float = 4.0):
        self._headers = {"X-NCP-APIGW-API-KEY-ID": client_id, "X-NCP-APIGW-API-KEY": secret}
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
            r = await client.get(URL, params={"query": q, "display": MAX_RESULTS, "sort": "random", "format": "json"},
                                 headers=self._headers, timeout=self._timeout)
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


_default: NaverLocalSearch | None = None


def get_naver_search() -> NaverLocalSearch | None:
    """검색 키가 있을 때만 쓴다(없으면 None)."""
    global _default
    if _default is None and config.NAVER_SEARCH_CLIENT_ID and config.NAVER_SEARCH_CLIENT_SECRET:
        _default = NaverLocalSearch(
            config.NAVER_SEARCH_CLIENT_ID, config.NAVER_SEARCH_CLIENT_SECRET,
            MonthlyCounter(config.NAVER_SEARCH_USAGE_FILE, config.NAVER_SEARCH_MONTHLY_LIMIT),
        )
    return _default
