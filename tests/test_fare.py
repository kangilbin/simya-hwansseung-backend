import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.db import session as db
from app.fare import router as fare_router
from app.main import app

OK = {"origin_lat": 37.49791, "origin_lng": 127.02761, "dest_lat": 37.4852, "dest_lng": 126.9015,
      "estimated_fare": 20600, "actual_fare": 22000}


@pytest.fixture()
def client(monkeypatch):
    eng = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    monkeypatch.setattr(db, "engine", eng)
    monkeypatch.setattr(db, "_sessionmaker", async_sessionmaker(eng, expire_on_commit=False))
    fare_router._hits.clear()
    with TestClient(app) as c:
        yield c


def test_report_ok_and_validation(client):
    assert client.post("/v1/fare-reports", json=OK).status_code == 201
    assert client.post("/v1/fare-reports", json={**OK, "actual_fare": 10}).status_code == 422
    assert client.post("/v1/fare-reports", json={**OK, "origin_lat": 999}).status_code == 422


def test_rate_limit(client):
    codes = [client.post("/v1/fare-reports", json=OK).status_code for _ in range(12)]
    assert codes[:10] == [201] * 10 and codes[10:] == [429, 429]


def test_no_user_identifiers_stored():
    from app.db.models import FareReport

    cols = {c.name for c in FareReport.__table__.columns}
    assert not cols & {"device_id", "user_id", "ip", "token"}
