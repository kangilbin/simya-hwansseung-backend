"""하차 후 택시를 잡기 쉬운 정류장 판별. 외진 곳(차고지 등)에 내리라고 안내하면 안 된다."""
import re
from collections import defaultdict

from .models import BusRoute

BANNED = re.compile(r"차고지|종점|회차|차량기지|가상|연수원|공영주차")
REASONS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"환승센터|환승주차"), "환승센터라 택시 잡기 쉬워요"),
    (re.compile(r"터미널"), "터미널이라 택시 잡기 쉬워요"),
    (re.compile(r"역(\d*번)?(출구)?(\.|$|앞|\d)|[가-힣]역$|역\d"), "역 앞이라 택시 잡기 쉬워요"),
    (re.compile(r"사거리|오거리|삼거리|교차로"), "큰 교차로라 택시 잡기 쉬워요"),
    (re.compile(r"병원|시장|광장"), "사람이 많은 곳이라 택시 잡기 쉬워요"),
]
# 주거지·시설 앞은 여러 노선이 서도 택시 잡기 어렵다 → 노선 수 예외에서 제외
RESIDENTIAL = re.compile(r"아파트|빌라|맨션|주공|단지|빌리지|타운|주민센터|파출소|초등|중학|고등|학교|공원|입구$|IC|JC|대교|톨게이트|터널|고가|나들목|분기점")
MULTI_ROUTE_MIN = 2  # N버스가 이 수 이상 서면 거점으로 본다


def build_index(routes: list[BusRoute]) -> dict[str, str]:
    """정류장 id → 택시 잡기 쉬운 이유. 목록에 없으면 추천하지 않는다."""
    routes_at: dict[str, set[str]] = defaultdict(set)
    for r in routes:
        for s in r.stops:
            routes_at[s.id].add(r.id)
    index: dict[str, str] = {}
    for r in routes:
        for s in r.stops:
            if s.id in index:
                continue
            if s.hub is False:  # 사람이 '택시 잡기 어려움'으로 지정 → 항상 제외
                continue
            if s.hub is True:  # 사람이 '택시 잘 잡힘'으로 지정 → 이름 규칙보다 우선
                index[s.id] = s.hub_note or "택시가 잘 잡히는 곳이에요"
                continue
            if s.auto_hub is False:  # 스크립트가 외곽·골목으로 분류
                continue
            if s.auto_hub is True:  # 스크립트가 역세권·큰길·환승 거점으로 분류
                index[s.id] = s.auto_note or "택시가 잘 잡히는 곳이에요"
                continue
            # 아직 태깅 전(DB 미사용·샘플 등)이면 이름 규칙으로 판단
            if BANNED.search(s.name):
                continue
            reason = next((msg for pat, msg in REASONS if pat.search(s.name)), None)
            if (
                reason is None
                and len(routes_at[s.id]) >= MULTI_ROUTE_MIN
                and not RESIDENTIAL.search(s.name)
            ):
                reason = "여러 심야버스가 서는 곳이라 택시 잡기 쉬워요"
            if reason:
                index[s.id] = reason
    return index
