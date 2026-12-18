"""좌표 계산. 길찾기 엔진(OSRM)으로 교체할 때는 road_distance_m 만 바꾸면 된다."""
from math import asin, cos, radians, sin, sqrt

CIRCUITY = 1.3  # 직선거리 → 실제 도로거리 보정(서울 평균)


def haversine_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6_371_000
    dlat, dlng = radians(lat2 - lat1), radians(lng2 - lng1)
    a = sin(dlat / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(dlng / 2) ** 2
    return 2 * r * asin(sqrt(a))


def road_distance_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    return haversine_m(lat1, lng1, lat2, lng2) * CIRCUITY
