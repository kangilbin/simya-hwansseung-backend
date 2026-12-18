"""서울시 버스 Open API 클라이언트 (data.go.kr '서울특별시_노선정보조회 서비스').
오프라인 동기화 스크립트에서만 사용한다. 런타임 요청은 스냅샷 JSON 만 읽어 호출량 0."""
import httpx

from app.core.config import SERVICE_KEY

BASE = "http://ws.bus.go.kr/api/rest/busRouteInfo"


class SeoulApiError(RuntimeError):
    pass


def _items(payload: dict) -> list[dict]:
    body = payload.get("msgBody") or {}
    items = body.get("itemList") or []
    return items if isinstance(items, list) else [items]


def _get(client: httpx.Client, op: str, **params) -> list[dict]:
    # 키는 이미 URL 인코딩된 상태라 params 로 넘기면 이중 인코딩된다 → 직접 붙인다.
    q = "&".join(f"{k}={v}" for k, v in {**params, "resultType": "json"}.items())
    r = client.get(f"{BASE}/{op}?serviceKey={SERVICE_KEY}&{q}", timeout=20)
    if r.status_code != 200:
        raise SeoulApiError(f"{op}: HTTP {r.status_code} {r.text[:120]}")
    data = r.json()
    code = (data.get("msgHeader") or {}).get("headerCd")
    if code not in (None, "0"):
        raise SeoulApiError(f"{op}: {(data.get('msgHeader') or {}).get('headerMsg')}")
    return _items(data)


def list_night_routes(client: httpx.Client) -> list[dict]:
    """이름이 N 으로 시작하는 노선만."""
    rows = _get(client, "getBusRouteList", strSrch="N")
    return [r for r in rows if str(r.get("busRouteNm", "")).startswith("N")]


def route_info(client: httpx.Client, route_id: str) -> dict:
    rows = _get(client, "getRouteInfo", busRouteId=route_id)
    return rows[0] if rows else {}


def list_stations(client: httpx.Client, route_id: str) -> list[dict]:
    rows = _get(client, "getStaionByRoute", busRouteId=route_id)  # 'Staion' 오타는 API 원본
    return sorted(rows, key=lambda r: int(r["seq"]))
