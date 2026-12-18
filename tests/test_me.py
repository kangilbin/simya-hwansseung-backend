import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.bus.provider import SampleBusProvider, get_provider
from app.db import session as db
from app.main import app

app.dependency_overrides[get_provider] = lambda: SampleBusProvider()

GANGNAM = {"name": "강남역", "lat": 37.4979, "lng": 127.0276}
GURO = {"name": "구로디지털단지", "lat": 37.4852, "lng": 126.9015}


@pytest.fixture()
def client(monkeypatch):
    eng = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})

    @event.listens_for(eng.sync_engine, "connect")
    def _fk(dbapi, _):  # SQLite 에서도 ON DELETE CASCADE 가 동작하도록
        dbapi.execute("PRAGMA foreign_keys=ON")

    monkeypatch.setattr(db, "engine", eng)
    monkeypatch.setattr(db, "_sessionmaker", async_sessionmaker(eng, expire_on_commit=False))
    with TestClient(app) as c:
        yield c


def auth(client):
    token = client.post("/v1/devices").json()["token"]
    return {"Authorization": f"Bearer {token}"}


def test_requires_token(client):
    assert client.get("/v1/me/favorites").status_code == 401
    assert client.get("/v1/me/favorites", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_favorites_home_overwrite_and_place_limit(client):
    h = auth(client)
    client.put("/v1/me/favorites", headers=h, json={"kind": "home", **GANGNAM})
    client.put("/v1/me/favorites", headers=h, json={"kind": "home", **GURO})
    favs = client.get("/v1/me/favorites", headers=h).json()
    assert len(favs) == 1 and favs[0]["name"] == "구로디지털단지"
    for i in range(20):
        assert client.put("/v1/me/favorites", headers=h, json={"kind": "place", **GANGNAM}).status_code == 200
    assert client.put("/v1/me/favorites", headers=h, json={"kind": "place", **GANGNAM}).status_code == 409


def test_favorites_are_private_per_device(client):
    a, b = auth(client), auth(client)
    fid = client.put("/v1/me/favorites", headers=a, json={"kind": "work", **GANGNAM}).json()["id"]
    assert client.get("/v1/me/favorites", headers=b).json() == []
    assert client.delete(f"/v1/me/favorites/{fid}", headers=b).status_code == 404
    assert client.delete(f"/v1/me/favorites/{fid}", headers=a).status_code == 204


def test_search_records_history_only_with_token(client):
    h = auth(client)
    body = {"origin": GANGNAM, "destination": GURO, "depart_at": "2026-12-18T00:30:00"}
    client.post("/v1/routes/search", json=body)  # 토큰 없음 → 기록 안 함
    assert client.get("/v1/me/history", headers=h).json() == []
    assert client.post("/v1/routes/search", json=body, headers=h).status_code == 200
    hist = client.get("/v1/me/history", headers=h).json()
    assert len(hist) == 1 and hist[0]["origin_name"] == "강남역"
    assert client.delete("/v1/me/history", headers=h).status_code == 204
    assert client.get("/v1/me/history", headers=h).json() == []


def test_fare_report_validation_and_rounding(client):
    h = auth(client)
    ok = {"origin_lat": 37.49791, "origin_lng": 127.02761, "dest_lat": 37.4852, "dest_lng": 126.9015,
          "estimated_fare": 20600, "actual_fare": 22000}
    assert client.post("/v1/me/fare-reports", headers=h, json=ok).status_code == 201
    assert client.post("/v1/me/fare-reports", headers=h, json={**ok, "actual_fare": 10}).status_code == 422


def test_delete_me_removes_everything(client):
    h = auth(client)
    client.put("/v1/me/favorites", headers=h, json={"kind": "home", **GANGNAM})
    assert client.delete("/v1/me", headers=h).status_code == 204
    assert client.get("/v1/me/favorites", headers=h).status_code == 401
