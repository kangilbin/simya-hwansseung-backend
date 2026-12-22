"""서울 중형택시 요금 추정(2023-02 개정 기준). 거리식 요금표와 할증은 이 파일에만 둔다.
길찾기 API가 주간 기준 요금을 주면 그 값을 우선 쓰고 할증만 여기서 얹는다."""
from datetime import datetime

BASE_FARE = 4800
BASE_DISTANCE_M = 1600
STEP_M = 131          # 이후 131m 마다 100원
STEP_FARE = 100
AVG_SPEED_KMH = 28.0  # 심야 평균 주행속도 (시간요금은 거리요금에 흡수해 근사)


def night_multiplier(at: datetime) -> float:
    h = at.hour
    if h >= 23 or h < 2:
        return 1.4
    if 2 <= h < 4:
        return 1.2
    if 22 <= h < 23:
        return 1.2
    return 1.0


OUT_OF_CITY_SURCHARGE = 0.2   # 시계외 할증: 서울 시계를 넘어 운행할 때 20%(심야 할증과 합산)


def estimate_fare(distance_m: float, at: datetime, cross_city: bool = False, api_fare: int | None = None) -> int:
    """api_fare: 길찾기 API(네이버 taxiFare)가 준 요금. 심야·시계외 할증까지 이미 반영된 값이라
    있으면 그대로 쓰고 할증을 다시 얹지 않는다. 없으면 거리식에 할증을 얹어 추정한다."""
    if api_fare is not None:
        return int(round(api_fare / 100.0)) * 100
    extra = max(0.0, distance_m - BASE_DISTANCE_M)
    fare = BASE_FARE + (extra / STEP_M) * STEP_FARE
    fare *= night_multiplier(at) + (OUT_OF_CITY_SURCHARGE if cross_city else 0.0)
    return int(round(fare / 100.0)) * 100  # 100원 단위


def estimate_minutes(distance_m: float) -> int:
    return max(3, round(distance_m / 1000 / AVG_SPEED_KMH * 60))
