"""택시가 잘 잡히는 거점을 공공데이터로 자동 태깅해 bus_stops.auto_hub 에 저장한다(한 번 돌리면 됨).
사람이 직접 지정한 is_major_hub 는 건드리지 않는다(항상 그 값이 우선).

판별 기준
  ① 지하철역 반경 N m 이내  (--subway-csv: 전국도시철도역사정보표준데이터)
  ② 정류장 이름 키워드      (역·사거리·터미널·시장·병원 등 → 거점 / 차고지·아파트·마을 등 → 제외)
  ③ 정차 노선 수            (--min-routes 이상이면 거점. 심야버스(N) 데이터만 있을 때는 3, 전체 버스면 8 권장)
사용: .venv/bin/python scripts/tag_hubs.py [--subway-csv 역사.csv] [--radius 150] [--min-routes 8] [--dry-run]
"""
import argparse
import asyncio
import csv
import re
import sys
from math import cos, radians
from pathlib import Path

from sqlalchemy import func, select, update

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.bus.hubs import BANNED, NOT_HUB, REASONS, RESIDENTIAL  # noqa: E402
from app.core.geo import haversine_m  # noqa: E402
from app.db import models as m  # noqa: E402
from app.db import session as db  # noqa: E402

LAT_KEYS = ("역위도", "위도", "lat", "latitude", "환승역y좌표", "y좌표")
LNG_KEYS = ("역경도", "경도", "lng", "lon", "longitude", "환승역x좌표", "x좌표")


def read_stations(path: str) -> list[tuple[float, float]]:
    """도시철도역사 CSV 에서 (위도, 경도) 목록. 인코딩(UTF-8/CP949)과 열 이름 차이를 흡수한다."""
    for enc in ("utf-8-sig", "cp949"):
        try:
            rows = list(csv.DictReader(open(path, encoding=enc, newline="")))
            break
        except UnicodeDecodeError:
            continue
    else:
        raise SystemExit("CSV 인코딩을 읽을 수 없습니다")
    if not rows:
        raise SystemExit("CSV 가 비어 있습니다")
    cols = rows[0].keys()
    lat_k = next((c for c in cols if c.strip().lower() in LAT_KEYS), None)
    lng_k = next((c for c in cols if c.strip().lower() in LNG_KEYS), None)
    if not lat_k or not lng_k:
        raise SystemExit(f"위도/경도 열을 찾지 못했습니다. 열: {list(cols)}")
    out = []
    for r in rows:
        try:
            out.append((float(r[lat_k]), float(r[lng_k])))
        except (TypeError, ValueError):
            continue
    return out


def near_station(lat: float, lng: float, stations, radius_m: int) -> bool:
    dlat = radius_m / 111_000
    dlng = radius_m / (111_000 * max(cos(radians(lat)), 0.01))
    return any(
        abs(a - lat) <= dlat and abs(b - lng) <= dlng and haversine_m(lat, lng, a, b) <= radius_m
        for a, b in stations
    )


def classify(name, lat, lng, n_routes, stations, radius_m, min_routes) -> tuple[bool | None, str]:
    """(True/False/None, 이유). False(외곽·골목)가 항상 먼저 — 아파트·차고지 앞은 역 근처여도 제외하지 않는 건 아래 순서 때문."""
    if BANNED.search(name):
        return False, "외곽·차고지"
    # 아파트·생활 시설 앞은 역 근처든 노선이 많든 제외(이름에 역·터미널·교차로 등이 직접 들어가면 예외)
    if NOT_HUB.search(name) and not any(pat.search(name) for pat, _ in REASONS):
        return False, "주거지·시설 앞"
    if stations and near_station(lat, lng, stations, radius_m):
        return True, "역 앞이라 택시 잡기 쉬워요"
    for pat, msg in REASONS:
        if pat.search(name):
            return True, msg
    if RESIDENTIAL.search(name):
        return False, "주거지·시설 앞"
    if n_routes >= min_routes:
        return True, "여러 버스가 서는 곳이라 택시 잡기 쉬워요"
    return None, ""


async def main(a: argparse.Namespace) -> None:
    if db.engine is None:
        raise SystemExit("DATABASE_URL 이 설정되지 않았습니다")
    stations = read_stations(a.subway_csv) if a.subway_csv else []
    print(f"지하철역 {len(stations)}곳 로드" if a.subway_csv else "지하철역 CSV 없음 → ①번 기준 생략")
    async for s in db.get_session():
        counts = dict((await s.execute(
            select(m.RouteStopRow.stop_id, func.count(func.distinct(m.RouteStopRow.route_id)))
            .group_by(m.RouteStopRow.stop_id)
        )).all())
        stops = (await s.execute(select(m.StopRow.id, m.StopRow.name, m.StopRow.lat, m.StopRow.lng))).all()
        groups: dict[tuple[bool | None, str], list[str]] = {}   # 같은 값끼리 모아 한 번에 저장한다
        tally = {True: 0, False: 0, None: 0}
        for sid, name, lat, lng in stops:
            flag, note = classify(name, lat, lng, counts.get(sid, 0), stations, a.radius, a.min_routes)
            tally[flag] += 1
            groups.setdefault((flag, note), []).append(sid)
        print(f"정류장 {len(stops)}곳 → 거점 {tally[True]} / 제외 {tally[False]} / 미분류 {tally[None]}")
        if a.dry_run:
            print("--dry-run: DB 에 저장하지 않았습니다")
            return
        for (flag, note), ids in groups.items():
            for i in range(0, len(ids), 1000):
                await s.execute(update(m.StopRow).where(m.StopRow.id.in_(ids[i:i + 1000])).values(auto_hub=flag, auto_note=note))
        await s.commit()
        print("DB 에 저장했습니다 (직접 지정한 is_major_hub 는 그대로)")
    await db.engine.dispose()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--subway-csv")
    ap.add_argument("--radius", type=int, default=150)
    ap.add_argument("--min-routes", type=int, default=8)
    ap.add_argument("--dry-run", action="store_true")
    asyncio.run(main(ap.parse_args()))
