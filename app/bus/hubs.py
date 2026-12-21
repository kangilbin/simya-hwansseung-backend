"""하차 후 택시를 잡기 쉬운 정류장 판별. 외진 곳(차고지 등)에 내리라고 안내하면 안 된다."""
import re
from collections import defaultdict

from .models import BusRoute

BANNED = re.compile(r"차고지|종점|회차|차량기지|가상|연수원|공영주차|미정차")
# 고속도로·도로 시설 위 정류장은 택시를 잡을 수 없고 내리기도 위험하다
HIGHWAY = re.compile(r"IC|JC|TG|톨게이트|나들목|분기점|터널|고가|졸음쉼터|휴게소")
# 이 버스가 서지 않는 정류장(이름에 표시됨)은 타는 곳으로도 내리는 곳으로도 쓸 수 없다
NO_STOP = re.compile(r"미정차|가상")
REASONS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"환승센터|환승주차"), "환승센터라 택시 잡기 쉬워요"),
    (re.compile(r"터미널"), "터미널이라 택시 잡기 쉬워요"),
    (re.compile(r"역(\d*번)?(출구)?(\.|$|앞|\d)|[가-힣]역$|역\d"), "역 앞이라 택시 잡기 쉬워요"),
    (re.compile(r"사거리|오거리|삼거리|교차로"), "큰 교차로라 택시 잡기 쉬워요"),
    (re.compile(r"병원|시장|광장"), "사람이 많은 곳이라 택시 잡기 쉬워요"),
]
# 주거지·시설 앞은 여러 노선이 서도 택시 잡기 어렵다 → 노선 수 예외에서 제외
RESIDENTIAL = re.compile(r"아파트|빌라|맨션|주공|단지|빌리지|타운|주민센터|파출소|초등|중학|고등|학교|공원|입구$|IC|JC|대교|톨게이트|터널|고가|나들목|분기점")
# 아파트 단지·생활 시설 앞은 역 근처든 노선이 많든 택시 잡기 어렵다(이름에 역·터미널·교차로 등이 직접 들어가면 예외)
APARTMENT = re.compile(
    r"아파트|빌라|맨션|주공|단지|빌리지|타운|푸르지오|센트레빌|수자인|래미안|자이|힐스테이트|편한세상|아이파크"
    r"|롯데캐슬|더샵|하이츠|팰리스|스위첸|위브|꿈에그린|트레지움|호반|캐슬"
)
FACILITY = re.compile(r"새마을금고|보훈회관|회관|문화원|경로당|어린이집|유치원|복지관|교회|성당|약수터|동사무소|예비군|사찰|보건지소|보건소|지소|지사|여고|여중|초교|고교|관리사무소|우체국|펌프장|빗물")
NOT_HUB = re.compile(APARTMENT.pattern + "|" + FACILITY.pattern)
MULTI_ROUTE_MIN = 8  # 버스(일반+심야)가 이 수 이상 서면 거점으로 본다. 노선 700여 개 기준(심야만 있을 때는 2~3)


def alight_note(stop, hubs: dict[str, str]) -> str | None:
    """이 정류장에서 내려도 되는가. 되면 안내 문구(없으면 빈 문자열), 안 되면 None.
    목표는 '대중교통으로 갈 수 있는 데까지 가고 남은 구간만 택시'라서, 거점이 아니어도 내릴 수 있다.
    다만 차고지·회차·아파트 단지 앞·생활시설 앞처럼 분명히 내리면 안 되는 곳과, 사람이 제외로 지정한 곳은 뺀다."""
    if stop.hub is False or BANNED.search(stop.name) or HIGHWAY.search(stop.name):
        return None  # 거점으로 분류돼 있어도 서지 않는 정류장·도로 시설은 내릴 수 없다
    if stop.id in hubs:
        return hubs[stop.id]
    if NOT_HUB.search(stop.name) and not any(p.search(stop.name) for p, _ in REASONS):
        return None
    return ""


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
            if reason is None and NOT_HUB.search(s.name):
                continue
            if (
                reason is None
                and len(routes_at[s.id]) >= MULTI_ROUTE_MIN
                and not RESIDENTIAL.search(s.name)
            ):
                reason = "여러 버스가 서는 곳이라 택시 잡기 쉬워요"
            if reason:
                index[s.id] = reason
    return index
