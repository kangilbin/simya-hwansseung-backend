import asyncio

import httpx
from fastapi.testclient import TestClient

from app.bus.provider import SampleBusProvider, get_provider
from app.core.usage import MonthlyCounter
from app.main import app
from app.place.geocode import NaverGeocoder, get_geocoder
from app.place.naver_local import NaverLocalSearch, get_naver_search
from app.place.search import looks_like_address, search_places

app.dependency_overrides[get_provider] = lambda: SampleBusProvider()
app.dependency_overrides[get_naver_search] = lambda: None   # 테스트가 실제 네이버를 부르지 않게
app.dependency_overrides[get_geocoder] = lambda: None

ITEMS = {"items": [
    {"title": "<b>래미안</b> 퍼스티지", "roadAddress": "서울특별시 서초구 반포대로 201", "address": "서울특별시 서초구 반포동 1", "mapx": "127.0010", "mapy": "37.5050"},
    {"title": "해운대 아이파크", "roadAddress": "부산 해운대구", "address": "", "mapx": "129.1600", "mapy": "35.1600"},   # 서비스 지역 밖
    {"title": "정수 좌표 아파트", "roadAddress": "서울 송파구", "address": "", "mapx": "1270500000", "mapy": "375000000"},   # 1e7 배 정수
]}


def test_naver_puts_apartments_before_shops(tmp_path):
    body = {"items": [
        {"title": "깐부치킨 은마아파트점", "category": "음식점>치킨", "roadAddress": "서울 강남구 도곡로 516", "address": "", "mapx": "1270632121", "mapy": "374993925"},
        {"title": "한보은마아파트", "category": "주택>아파트", "roadAddress": "서울 강남구 삼성로 212", "address": "", "mapx": "1270650701", "mapy": "374977414"},
    ]}
    async def run():
        n, client = _naver(tmp_path, lambda req: httpx.Response(200, json=body))
        async with client:
            return await n.search("은마아파트", client)
    assert [h.name for h in asyncio.run(run())] == ["한보은마아파트", "깐부치킨 은마아파트점"]


def _naver(tmp_path, handler, limit=100):
    n = NaverLocalSearch("id", "secret", MonthlyCounter(tmp_path / "u.json", limit))
    return n, httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_local_search_and_default():
    with TestClient(app) as c:
        hits = c.get("/v1/places/search", params={"q": "강남"}).json()
        assert hits and hits[0]["name"] == "강남역"
        assert len(c.get("/v1/places/search").json()) == 6


def test_naver_maps_fields_and_filters(tmp_path):
    async def run():
        n, client = _naver(tmp_path, lambda req: httpx.Response(200, json=ITEMS))
        async with client:
            return await n.search("래미안", client)
    hits = asyncio.run(run())
    assert [h.name for h in hits] == ["래미안 퍼스티지", "정수 좌표 아파트"]   # 태그 제거, 서비스 지역 밖 제외
    assert (hits[0].lat, hits[0].lng, hits[0].source) == (37.505, 127.001, "naver")   # mapx=경도, mapy=위도
    assert hits[0].address == "서울특별시 서초구 반포대로 201"
    assert (hits[1].lat, hits[1].lng) == (37.5, 127.05)   # 1e7 배 정수 좌표도 도(度)로 변환


def test_naver_caches_and_stops_at_monthly_limit(tmp_path):
    calls = []
    def handler(req):
        calls.append(1)
        return httpx.Response(200, json=ITEMS)
    async def run():
        n, client = _naver(tmp_path, handler, limit=2)
        async with client:
            await n.search("래미안", client)
            await n.search("래미안", client)                  # 캐시 → 호출 안 함
            await n.search("자이", client)
            return await n.search("힐스테이트", client)        # 상한(2회) 뒤 → 호출하지 않고 빈 목록
    assert asyncio.run(run()) == [] and len(calls) == 2


def test_naver_failure_returns_empty(tmp_path):
    async def run():
        n, client = _naver(tmp_path, lambda req: httpx.Response(403))
        async with client:
            return await n.search("래미안", client)
    assert asyncio.run(run()) == []


def test_search_merges_stops_and_naver(tmp_path):
    calls = []
    def handler(req):
        calls.append(1)
        return httpx.Response(200, json=ITEMS)
    async def run():
        n, client = _naver(tmp_path, handler)
        async with client:
            far = await search_places("래미안", SampleBusProvider(), client, n)   # 로컬에 없음 → 네이버 호출
            near = await search_places("강남", SampleBusProvider(), client, n)    # 강남역 1건뿐이라 부족 → 네이버도 호출
            return far, near
    far, near = asyncio.run(run())
    assert any(h.source == "naver" for h in far) and len(calls) == 2
    assert near[0].name == "강남역"   # 역·정류장 결과가 먼저


def test_query_too_long_rejected():
    with TestClient(app) as c:
        assert c.get("/v1/places/search", params={"q": "가" * 41}).status_code == 422


def test_health_db_without_database_url():
    with TestClient(app) as c:
        r = c.get("/health/db").json()
        # DATABASE_URL 이 없으면 configured=false, 있으면 연결 여부만 확인한다
        assert "configured" in r and "ok" in r


ADDR = {"status": "OK", "addresses": [
    {"roadAddress": "서울특별시 강남구 테헤란로 152", "jibunAddress": "서울특별시 강남구 역삼동 737", "x": "127.0365", "y": "37.5005"},
    {"roadAddress": "부산광역시 해운대구 센텀로 1", "jibunAddress": "", "x": "129.13", "y": "35.17"},   # 서비스 지역 밖
]}


def _geo(tmp_path, handler, limit=100):
    g = NaverGeocoder("id", "secret", MonthlyCounter(tmp_path / "g.json", limit))
    return g, httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_geocode_maps_fields_and_filters(tmp_path):
    async def run():
        g, client = _geo(tmp_path, lambda req: httpx.Response(200, json=ADDR))
        async with client:
            return await g.search("테헤란로 152", client)
    hits = asyncio.run(run())
    assert len(hits) == 1   # 서비스 지역 밖 제외
    h = hits[0]
    assert h.name == "서울특별시 강남구 테헤란로 152" and h.address == "서울특별시 강남구 역삼동 737"
    assert (h.lat, h.lng, h.source) == (37.5005, 127.0365, "address")   # x=경도, y=위도


def test_geocode_failure_returns_empty(tmp_path):
    async def run():
        g, client = _geo(tmp_path, lambda req: httpx.Response(403))
        async with client:
            return await g.search("테헤란로 152", client)
    assert asyncio.run(run()) == []


def test_looks_like_address():
    assert looks_like_address("테헤란로 152") and looks_like_address("역삼동 737") and looks_like_address("반포대로 275-1")
    assert not looks_like_address("래미안퍼스티지") and not looks_like_address("2호선 강남") and not looks_like_address("하남시청")


def _both(tmp_path, naver_body, geo_body, seen):
    """네이버 지역 검색·Geocoding 을 주소(host)로 구분해 응답하는 가짜 서버 하나."""
    def handler(req):
        if "map-geocode" in req.url.path:
            seen.append("geo")
            return httpx.Response(200, json=geo_body)
        seen.append("naver")
        return httpx.Response(200, json=naver_body)
    n = NaverLocalSearch("id", "secret", MonthlyCounter(tmp_path / "n.json", 100))
    g = NaverGeocoder("id", "secret", MonthlyCounter(tmp_path / "g.json", 100))
    return n, g, httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_address_goes_to_geocode_first_and_name_to_local_search_first(tmp_path):
    seen = []
    async def run():
        n, g, client = _both(tmp_path, ITEMS, ADDR, seen)
        async with client:
            a = await search_places("테헤란로 152", SampleBusProvider(), client, n, g)   # 주소 모양 → Geocoding 먼저, 찾았으니 끝
            b = await search_places("래미안", SampleBusProvider(), client, n, g)          # 이름 → 지역 검색 먼저, 찾았으니 끝
            return a, b
    a, b = asyncio.run(run())
    assert seen == ["geo", "naver"]
    assert any(h.source == "address" for h in a) and any(h.source == "naver" for h in b)


def test_falls_back_to_other_source_when_first_is_empty(tmp_path):
    seen = []
    async def run():
        n, g, client = _both(tmp_path, {"items": []}, ADDR, seen)
        async with client:
            return await search_places("테헤란로", SampleBusProvider(), client, n, g)   # 주소 모양 아님 → 지역 검색(빔) → Geocoding
    hits = asyncio.run(run())
    assert seen == ["naver", "geo"] and any(h.source == "address" for h in hits)
