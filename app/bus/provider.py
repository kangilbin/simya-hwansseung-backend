import json
from typing import Protocol

from app.core.config import NIGHT_ROUTES_JSON

from .models import BusRoute, Stop
from .sample_data import SAMPLE_ROUTES


class BusProvider(Protocol):
    def night_routes(self) -> list[BusRoute]: ...


class SampleBusProvider:
    """개발용 샘플(근사 좌표). 실제 노선과 다름."""

    def night_routes(self) -> list[BusRoute]:
        return SAMPLE_ROUTES


class SnapshotBusProvider:
    """scripts/sync_seoul_night_routes.py 가 만든 실데이터 스냅샷. 메모리에 한 번만 로드."""

    def __init__(self, path=NIGHT_ROUTES_JSON):
        raw = json.loads(path.read_text())
        self._routes = [
            BusRoute(
                id=r["id"],
                name=r["name"],
                fare=r["fare"],
                interval_min=r.get("interval_min", 30),
                service_start_min=r.get("service_start_min", 23 * 60 + 30),
                service_end_min=r.get("service_end_min", 5 * 60),
                stops=tuple(
                    Stop(
                        s["id"], s["name"], s["lat"], s["lng"],
                        s.get("direction", ""), s.get("is_turn", False),
                    )
                    for s in r["stops"]
                    if "(가상)" not in s["name"]  # 실제로 서지 않는 가상 정류장 제외
                ),
            )
            for r in raw
        ]

    def night_routes(self) -> list[BusRoute]:
        return self._routes


class StaticBusProvider:
    """DB 에서 읽어 메모리에 올려 둔 노선."""

    def __init__(self, routes: list[BusRoute]):
        self._routes = routes

    def night_routes(self) -> list[BusRoute]:
        return self._routes


_cached: BusProvider | None = None


async def reload_from_db() -> int:
    """DB 의 최신 노선을 읽어 메모리의 노선을 교체한다. 읽다가 실패하면 기존 데이터를 그대로 쓴다(예외는 호출자에게 전달)."""
    from app.bus.repo import load_routes
    from app.db import session as db
    from app.route.search_night_route import clear_hub_cache

    async for s in db.get_session():
        routes = await load_routes(s)
    if not routes:
        raise RuntimeError("DB 에 노선이 없어 교체하지 않았습니다")
    set_provider(StaticBusProvider(routes))  # 교체는 마지막에 한 번에
    clear_hub_cache()
    return len(routes)


def set_provider(p: BusProvider | None) -> None:
    global _cached
    _cached = p


def get_provider() -> BusProvider:
    """DB(시작 시 적재) → 스냅샷 JSON → 샘플 순으로 사용."""
    global _cached
    if _cached is None:
        _cached = SnapshotBusProvider() if NIGHT_ROUTES_JSON.exists() else SampleBusProvider()
    return _cached
