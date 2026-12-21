"""좌표 계산. 길찾기 엔진(OSRM)으로 교체할 때는 road_distance_m 만 바꾸면 된다."""
from math import asin, cos, radians, sin, sqrt

# 직선거리 → 실제 도로거리 보정. 수도권 버스 정류장 쌍 75개를 OSRM 도로거리와 비교해 정함(2026-12):
# 직선 1.5~6km 중앙값 약 1.37, 6~30km 중앙값 약 1.20~1.22. 중간 구간은 선형 보간.
CIRCUITY_SHORT = 1.37   # 직선 4km 이하
CIRCUITY_LONG = 1.22    # 직선 10km 이상
_SHORT_M, _LONG_M = 4_000, 10_000


def circuity(straight_m: float) -> float:
    if straight_m <= _SHORT_M:
        return CIRCUITY_SHORT
    if straight_m >= _LONG_M:
        return CIRCUITY_LONG
    t = (straight_m - _SHORT_M) / (_LONG_M - _SHORT_M)
    return CIRCUITY_SHORT + (CIRCUITY_LONG - CIRCUITY_SHORT) * t


def haversine_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6_371_000
    dlat, dlng = radians(lat2 - lat1), radians(lng2 - lng1)
    a = sin(dlat / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(dlng / 2) ** 2
    return 2 * r * asin(sqrt(a))


def road_distance_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    d = haversine_m(lat1, lng1, lat2, lng2)
    return d * circuity(d)
