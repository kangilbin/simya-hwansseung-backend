"""서울시 버스 Open API 클라이언트 (data.go.kr '서울특별시_노선정보조회 서비스').
오프라인 동기화 스크립트에서만 사용한다. 런타임 요청은 스냅샷 JSON 만 읽어 호출량 0."""
import httpx

from app.core.config import SERVICE_KEY

BASE = "http://ws.bus.go.kr/api/rest/busRouteInfo"
ARRIVE_BASE = "http://ws.bus.go.kr/api/rest/arrive"


class SeoulApiError(RuntimeError):
    pass


def _items(payload: dict) -> list[dict]:
    body = payload.get("msgBody") or {}
    items = body.get("itemList") or []
    return items if isinstance(items, list) else [items]


def _get(client: httpx.Client, op: str, base: str = BASE, **params) -> list[dict]:
    # 키는 이미 URL 인코딩된 상태라 params 로 넘기면 이중 인코딩된다 → 직접 붙인다.
    q = "&".join(f"{k}={v}" for k, v in {**params, "resultType": "json"}.items())
    r = client.get(f"{base}/{op}?serviceKey={SERVICE_KEY}&{q}", timeout=20)
    if r.status_code != 200:
        raise SeoulApiError(f"{op}: HTTP {r.status_code} {r.text[:120]}")
    try:
        data = r.json()
    except ValueError:  # 한도 초과·키 오류는 HTTP 200 에 XML 로 오기도 한다
        raise SeoulApiError(f"{op}: JSON 이 아닌 응답 {r.text[:120]}") from None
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


def _tm_to_min(tm: str | None) -> int | None:
    """'20261221234600' → 23*60+46. 비었거나 형식이 다르면 None."""
    t = (tm or "").strip()
    if len(t) >= 12 and t.isdigit():
        return int(t[8:10]) * 60 + int(t[10:12])
    return None


def stop_times(client: httpx.Client, route_id: str) -> dict[int, tuple[int, int, str]]:
    """노선의 정류소별 첫차·막차. {정류소 순번: (첫차분, 막차분, 정류소명)}. 시각이 없는 정류소(기점 등)는 빠진다.
    getArrInfoByRouteAll 은 실시간 도착도 함께 주지만 여기서는 시각만 쓴다."""
    try:
        rows = _get(client, "getArrInfoByRouteAll", base=ARRIVE_BASE, busRouteId=route_id)
    except SeoulApiError as e:
        if "결과가 없" in str(e):  # 운행이 끝났거나 데이터가 없는 노선
            return {}
        raise
    out: dict[int, tuple[int, int, str]] = {}
    for r in rows:
        first, last = _tm_to_min(r.get("firstTm")), _tm_to_min(r.get("lastTm"))
        ord_ = str(r.get("staOrd", "")).strip()
        if first is not None and last is not None and ord_.isdigit():
            out[int(ord_)] = (first, last, str(r.get("stNm", "")))
    return out
