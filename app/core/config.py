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
            os.environ.setdefault(k.strip(), v.strip())


_load_dotenv()

# data.go.kr 에서 복사한 인코딩 키 그대로(%2F, %3D 포함)를 쓴다.
SERVICE_KEY = os.environ.get("TAGO_SERVICE_KEY", "")
GG_SERVICE_KEY = os.environ.get("GG_SERVICE_KEY") or SERVICE_KEY  # 경기도 버스노선 조회 (data.go.kr 계정 키 하나로 공통이라 따로 두지 않아도 됨)
SEOUL_OPENAPI_KEY = os.environ.get("SEOUL_OPENAPI_KEY", "")  # 서울 열린데이터광장(지하철 막차)
# 데이터 재로드 같은 관리 기능용 토큰. 비워 두면 관리 기능이 꺼진다.
ADMIN_TOKEN = os.environ.get("ADMIN_TOKEN", "")
NIGHT_ROUTES_JSON = _ROOT / "data" / "night_routes.json"

# 기본은 SQLite 파일(설치·서버 불필요). PostgreSQL 로 옮길 땐 postgresql+psycopg://사용자:비번@호스트:포트/DB
DATABASE_URL = os.environ.get("DATABASE_URL") or f"sqlite+aiosqlite:///{_ROOT / 'data' / 'simya.db'}"
