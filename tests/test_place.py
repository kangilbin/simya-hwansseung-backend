from fastapi.testclient import TestClient

from app.bus.provider import SampleBusProvider, get_provider
from app.main import app

app.dependency_overrides[get_provider] = lambda: SampleBusProvider()


def test_local_search_and_default():
    with TestClient(app) as c:
        hits = c.get("/v1/places/search", params={"q": "강남"}).json()
        assert hits and hits[0]["name"] == "강남역"
        assert len(c.get("/v1/places/search").json()) == 6


def test_query_too_long_rejected():
    with TestClient(app) as c:
        assert c.get("/v1/places/search", params={"q": "가" * 41}).status_code == 422


def test_health_db_without_database_url():
    with TestClient(app) as c:
        r = c.get("/health/db").json()
        # DATABASE_URL 이 없으면 configured=false, 있으면 연결 여부만 확인한다
        assert "configured" in r and "ok" in r
