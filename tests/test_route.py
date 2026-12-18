from datetime import datetime

from fastapi.testclient import TestClient

from app.main import app
from app.taxi.fare import estimate_fare

from app.bus.provider import SampleBusProvider, get_provider

app.dependency_overrides[get_provider] = lambda: SampleBusProvider()
client = TestClient(app)


def test_fare_night_surcharge():
    day = estimate_fare(10_000, datetime(2026, 1, 1, 14))
    night = estimate_fare(10_000, datetime(2026, 1, 1, 23, 30))
    assert night > day and abs(night / day - 1.4) < 0.05


def test_search_gangnam_to_guro():
    body = {
        "origin": {"name": "강남역", "lat": 37.4979, "lng": 127.0276},
        "destination": {"name": "구로디지털단지", "lat": 37.4852, "lng": 126.9015},
        "depart_at": "2026-12-18T00:30:00",
    }
    r = client.post("/v1/routes/search", json=body)
    assert r.status_code == 200
    opts = r.json()["options"]
    assert opts[0]["total_fare"] <= opts[-1]["total_fare"]
    assert any(o["kind"] == "bus_taxi" for o in opts)
    assert any(o["kind"] == "taxi" for o in opts)


GANGNAM_GURO = {
    "origin": {"name": "강남역", "lat": 37.4979, "lng": 127.0276},
    "destination": {"name": "구로디지털단지", "lat": 37.4852, "lng": 126.9015},
}


def test_no_night_bus_in_daytime():
    r = client.post("/v1/routes/search", json={**GANGNAM_GURO, "depart_at": "2026-12-18T14:00:00"})
    kinds = [o["kind"] for o in r.json()["options"]]
    assert kinds == ["taxi"]


def test_far_origin_excludes_bus():
    body = {
        "origin": {"name": "먼 곳", "lat": 37.30, "lng": 127.30},
        "destination": GANGNAM_GURO["destination"],
        "depart_at": "2026-12-18T00:30:00",
    }
    kinds = [o["kind"] for o in client.post("/v1/routes/search", json=body).json()["options"]]
    assert kinds == ["taxi"]


def test_saving_threshold_and_sorted():
    r = client.post("/v1/routes/search", json={**GANGNAM_GURO, "depart_at": "2026-12-18T00:30:00"})
    opts = r.json()["options"]
    fares = [o["total_fare"] for o in opts]
    assert fares == sorted(fares)
    assert all(o["saved"] >= 1000 for o in opts if o["kind"] == "bus_taxi")


def test_invalid_coordinates_rejected():
    body = {"origin": {"lat": 999, "lng": 0}, "destination": {"lat": 0, "lng": 0}}
    assert client.post("/v1/routes/search", json=body).status_code == 422
