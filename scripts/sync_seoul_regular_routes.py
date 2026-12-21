"""서울 일반(간선·지선·마을·순환·광역·공항) 버스 노선·정류장·첫차막차를 받아 data/regular_routes.json 에 저장한다.

- 이어받기: 노선 하나를 받을 때마다 파일에 저장한다. 호출 한도로 끊겨도 다시 실행하면 받은 노선은 건너뛴다.
- 심야(N) 노선은 sync_seoul_night_routes.py 가 담당하므로 여기서는 제외한다.
- 경기(8)·인천(7)·폐지(9) 노선은 서울시 API 의 시간표가 불완전해 제외한다(경기는 경기도 API 로 따로 받을 예정).

사용: .venv/bin/python scripts/sync_seoul_regular_routes.py [--limit 50] [--refresh-index]
"""
import json
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from app.bus import seoul_api  # noqa: E402
from app.core.config import SERVICE_KEY  # noqa: E402
from sync_seoul_night_routes import to_snapshot_route  # noqa: E402

DATA = Path(__file__).resolve().parents[1] / "data"
INDEX_FILE = DATA / "seoul_route_index.json"      # 노선 목록 캐시
OUT_FILE = DATA / "regular_routes.json"           # {routeId: 스냅샷 노선}

# routeType: 1 공항 2 마을 3 간선 4 지선 5 순환 6 광역 0 공용
SEOUL_TYPES = {"0", "1", "2", "3", "4", "5", "6"}
# ⚠ 요금은 노선 종류별 대표값(카드 기준)이며 최신 요금표와 대조가 필요하다.
FARE_BY_TYPE = {"0": 1500, "1": 3000, "2": 1200, "3": 1500, "4": 1500, "5": 1500, "6": 3000}
# 노선명 검색은 부분 일치라 여러 글자로 반복 조회해 합친다.
KEYWORDS = list("0123456789") + list("강서마종관동노구금영용성송은양중도광서북남초송") + ["N", "M", "A", "B", "C"]
CONSECUTIVE_ERRORS_LIMIT = 3


def load_index(client: httpx.Client, refresh: bool) -> list[dict]:
    if INDEX_FILE.exists() and not refresh:
        return json.loads(INDEX_FILE.read_text())
    seen: dict[str, dict] = {}
    for kw in KEYWORDS:
        for r in seoul_api._get(client, "getBusRouteList", strSrch=kw):
            seen[str(r["busRouteId"])] = r
        time.sleep(0.1)
    rows = sorted(seen.values(), key=lambda r: r["busRouteNm"])
    INDEX_FILE.parent.mkdir(exist_ok=True)
    INDEX_FILE.write_text(json.dumps(rows, ensure_ascii=False))
    return rows


def main() -> int:
    if not SERVICE_KEY:
        print("TAGO_SERVICE_KEY 가 backend/.env 에 없습니다.")
        return 1
    limit = int(sys.argv[sys.argv.index("--limit") + 1]) if "--limit" in sys.argv else None
    done: dict[str, dict] = json.loads(OUT_FILE.read_text()) if OUT_FILE.exists() else {}

    with httpx.Client() as c:
        try:
            index = load_index(c, "--refresh-index" in sys.argv)
        except seoul_api.SeoulApiError as e:
            print(f"노선 목록 호출 실패: {e}")
            return 2
        targets = [
            r for r in index
            if str(r.get("routeType")) in SEOUL_TYPES and not str(r["busRouteNm"]).startswith("N")
        ]
        todo = [r for r in targets if str(r["busRouteId"]) not in done]
        print(f"서울 일반 노선 {len(targets)}개 중 받은 것 {len(targets) - len(todo)}개, 남은 것 {len(todo)}개")
        if limit:
            todo = todo[:limit]

        errors = 0
        for n, r in enumerate(todo, 1):
            rid = str(r["busRouteId"])
            try:
                stations = seoul_api.list_stations(c, rid)
                info = seoul_api.route_info(c, rid)
            except (seoul_api.SeoulApiError, httpx.HTTPError) as e:
                errors += 1
                print(f"  ! {r['busRouteNm']}: {str(e)[:100]}")
                if errors >= CONSECUTIVE_ERRORS_LIMIT:
                    print("연속 실패 — 호출 한도 등으로 보고 중단합니다. 받은 것은 저장되어 있으니 나중에 다시 실행하세요.")
                    break
                continue
            errors = 0
            route = to_snapshot_route(r, stations, info)
            route["fare"] = FARE_BY_TYPE.get(str(r.get("routeType")), 1500)
            route["kind"] = "regular"
            route["route_type"] = str(r.get("routeType"))
            done[rid] = route
            if n % 20 == 0:  # 20개마다 저장(끊겨도 손실 최소화)
                OUT_FILE.write_text(json.dumps(done, ensure_ascii=False))
                print(f"  {n}/{len(todo)} 저장")
            time.sleep(0.15)

    OUT_FILE.write_text(json.dumps(done, ensure_ascii=False))
    print(f"저장 완료: 총 {len(done)}개 노선 → {OUT_FILE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
