"""장소 검색: ① 주요 역·N버스 정류장 이름 → ② 부족하면 네이버(이름은 지역 검색, 주소는 Geocoding). 키가 없으면 OSM Nominatim 으로 보충.
지도앱처럼 이름·주소 어느 쪽을 입력해도 찾도록, 주소처럼 보이면 Geocoding 을 먼저·아니면 지역 검색을 먼저 부르고 비면 다른 쪽으로 간다.
Nominatim 이용정책: 초당 1회 이하, User-Agent 필수, 자동완성 용도 금지 → 호출 제한+캐시(키가 없을 때만 쓰는 임시 경로)."""
import asyncio
import time
from collections import OrderedDict

import httpx

from app.bus.provider import BusProvider
from app.core.geo import haversine_m

from .geocode import NaverGeocoder
from .naver_local import NaverLocalSearch
from .landmarks import LANDMARKS
from .schemas import PlaceHit

NOMINATIM = "https://nominatim.openstreetmap.org/search"
UA = "simya-hwansseung/0.1"
VIEWBOX = "126.7,37.75,127.3,37.4"  # 서울 및 인접 권역
MAX_RESULTS = 8
_cache: OrderedDict[str, list[PlaceHit]] = OrderedDict()
_lock = asyncio.Lock()
_last_call = 0.0


def search_local(q: str, provider: BusProvider) -> list[PlaceHit]:
    hits: dict[str, PlaceHit] = {}
    for name, lat, lng in LANDMARKS:
        if q in name:
            hits[name] = PlaceHit(name=name, address="", lat=lat, lng=lng, source="landmark")
    for route in provider.night_routes():
        for s in route.stops:
            if q in s.name and s.name not in hits:
                hits[s.name] = PlaceHit(name=s.name, address="버스정류장", lat=s.lat, lng=s.lng, source="stop")
    ranked = sorted(hits.values(), key=lambda h: (not h.name.startswith(q), len(h.name)))
    return ranked[:MAX_RESULTS]


async def _nominatim(q: str, client: httpx.AsyncClient) -> list[PlaceHit]:
    global _last_call
    async with _lock:  # 직렬화 + 1초 간격
        wait = 1.1 - (time.monotonic() - _last_call)
        if wait > 0:
            await asyncio.sleep(wait)
        _last_call = time.monotonic()
        r = await client.get(
            NOMINATIM,
            params={"q": q, "format": "jsonv2", "countrycodes": "kr", "limit": 5,
                    "accept-language": "ko", "viewbox": VIEWBOX, "bounded": 1},
            headers={"User-Agent": UA},
            timeout=8,
        )
    r.raise_for_status()
    out = []
    for x in r.json():
        parts = [p.strip() for p in x["display_name"].split(",")]
        out.append(PlaceHit(name=parts[0], address=" ".join(parts[1:4]),
                            lat=float(x["lat"]), lng=float(x["lon"]), source="osm"))
    return out


_ADDR_WORD = ("로", "길", "동", "읍", "면", "리")


def looks_like_address(q: str) -> bool:
    """'테헤란로 152', '역삼동 737', '반포대로 275-1' 처럼 번지수가 붙은 주소 모양인가."""
    return any(c.isdigit() for c in q) and any(w in q for w in _ADDR_WORD)


async def _remote_hits(q: str, client: httpx.AsyncClient, naver: NaverLocalSearch | None,
                       geocoder: NaverGeocoder | None) -> list[PlaceHit]:
    if naver is None and geocoder is None:
        return await _osm_cached(q, client)
    order = [geocoder, naver] if looks_like_address(q) else [naver, geocoder]
    for source in order:
        if source is not None and (hits := await source.search(q, client)):
            return hits   # 먼저 찾은 쪽만 쓴다(비었을 때만 다른 쪽을 호출해 비용을 아낀다)
    return []


async def _osm_cached(q: str, client: httpx.AsyncClient) -> list[PlaceHit]:
    if q in _cache:
        _cache.move_to_end(q)
        return _cache[q]
    try:
        remote = await _nominatim(q, client)
    except (httpx.HTTPError, ValueError, KeyError):
        remote = []  # 외부 실패는 로컬 결과만으로 응답
    _cache[q] = remote
    if len(_cache) > 500:
        _cache.popitem(last=False)
    return remote


async def search_places(q: str, provider: BusProvider, client: httpx.AsyncClient,
                        naver: NaverLocalSearch | None = None, geocoder: NaverGeocoder | None = None) -> list[PlaceHit]:
    q = q.strip()
    if not q:
        return [PlaceHit(name=n, address="", lat=la, lng=ln, source="landmark") for n, la, ln in LANDMARKS[:6]]
    local = search_local(q, provider)
    if len(local) >= 3 or len(q) < 2:
        return local
    remote = await _remote_hits(q, client, naver, geocoder)
    seen = {h.name for h in local}
    merged = local + [h for h in remote if h.name not in seen]
    # 중복 좌표(같은 곳의 다른 출구) 정리
    uniq: list[PlaceHit] = []
    for h in merged:
        if all(haversine_m(h.lat, h.lng, u.lat, u.lng) > 60 for u in uniq):
            uniq.append(h)
    return uniq[:MAX_RESULTS]
