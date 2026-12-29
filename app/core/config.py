"""환경설정. .env 를 의존성 없이 읽는다 (키는 절대 코드/로그에 넣지 않는다)."""
import os
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]


def _load_dotenv() -> None:
    f = _ROOT / ".env"
    if not f.exists():
        return
    for line in f.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":  # KEY="값" 처럼 따옴표로 감싼 값(도커 컴포즈와 같은 해석)
                v = v[1:-1]
            os.environ.setdefault(k.strip(), v)


_load_dotenv()

# data.go.kr 에서 복사한 인코딩 키 그대로(%2F, %3D 포함)를 쓴다.
SERVICE_KEY = os.environ.get("TAGO_SERVICE_KEY", "")
SEOUL_OPENAPI_KEY = os.environ.get("SEOUL_OPENAPI_KEY", "")  # 서울 열린데이터광장 실시간 지하철 인증키
# 지하철 실시간 도착. 앱 화면이 준비되기 전에는 꺼 둔다(SUBWAY_LIVE=1 로 켠다).
SUBWAY_LIVE = os.environ.get("SUBWAY_LIVE", "") == "1"
# 테스트 전용: 서버의 '지금'을 이 시각으로 친다(예: 2027-01-01T23:30, KST). 서버를 켠 뒤로 흐른 시간만큼 같이 흐른다.
# 켜져 있으면 실시간 도착(지금 시각의 값)은 붙이지 않는다. .env 에 넣지 말고 실행할 때만 준다.
FAKE_NOW = os.environ.get("FAKE_NOW", "")
SUBWAY_DAILY_LIMIT = int(os.environ.get("SUBWAY_DAILY_LIMIT", "950"))   # 한도 1,000건. 활용사례 등록 뒤 올린다
SUBWAY_USAGE_FILE = _ROOT / "data" / "subway_usage.json"
SEOUL_TIMES_FILE = _ROOT / "data" / "seoul_times_cache.json"   # 당일 조회한 서울 정류소별 첫차·막차
# 네이버 클라우드 Maps(길찾기 Directions 5). 비어 있으면 길찾기를 쓰지 않고 직선 기반 추정으로만 계산한다.
NAVER_MAPS_CLIENT_ID = os.environ.get("NAVER_MAPS_CLIENT_ID", "")
NAVER_MAPS_CLIENT_SECRET = os.environ.get("NAVER_MAPS_CLIENT_SECRET", "")
# 무료 이용량(월 60,000건)을 넘기지 않으려는 자체 상한. 넘으면 호출하지 않고 추정값을 쓴다.
DIRECTIONS_MONTHLY_LIMIT = int(os.environ.get("DIRECTIONS_MONTHLY_LIMIT", "50000"))
DIRECTIONS_USAGE_FILE = _ROOT / "data" / "directions_usage.json"
# 네이버 API HUB 검색(지역 검색: 이름·주소). Maps 키와는 별도로 신청한 키다. 비어 있으면 OSM Nominatim 으로 보충한다.
NAVER_SEARCH_CLIENT_ID = os.environ.get("NAVER_SEARCH_CLIENT_ID", "")
NAVER_SEARCH_CLIENT_SECRET = os.environ.get("NAVER_SEARCH_CLIENT_SECRET", "")
# 유료 전환 후 비용이 새지 않게 두는 월 호출 상한(검색 API 월 한도는 775,000건).
NAVER_SEARCH_MONTHLY_LIMIT = int(os.environ.get("NAVER_SEARCH_MONTHLY_LIMIT", "700000"))
NAVER_SEARCH_USAGE_FILE = _ROOT / "data" / "naver_search_usage.json"
# 네이버 Geocoding(주소→좌표). 지금 쓰는 Maps 키를 쓴다. 무료 이용량(월 3,000,000건) 안에서 자체 상한을 둔다.
GEOCODE_MONTHLY_LIMIT = int(os.environ.get("GEOCODE_MONTHLY_LIMIT", "1000000"))
GEOCODE_USAGE_FILE = _ROOT / "data" / "geocode_usage.json"
# 데이터 재로드 같은 관리 기능용 토큰. 비워 두면 관리 기능이 꺼진다.
ADMIN_TOKEN = os.environ.get("ADMIN_TOKEN", "")
# 월간 데이터 갱신을 이 서버에서 돌릴지(app/batch.py). 개발용 서버가 같은 DB 를 함께 갱신하지 않게 기본은 꺼 둔다.
MONTHLY_REFRESH = os.environ.get("MONTHLY_REFRESH", "") == "1"
NIGHT_ROUTES_JSON = _ROOT / "data" / "night_routes.json"

# MariaDB: mysql+aiomysql://사용자:비번@호스트:3306/DB이름 (.env 에만 적는다). 비우면 SQLite 파일을 쓴다.
DATABASE_URL = os.environ.get("DATABASE_URL") or f"sqlite+aiosqlite:///{_ROOT / 'data' / 'simya.db'}"
