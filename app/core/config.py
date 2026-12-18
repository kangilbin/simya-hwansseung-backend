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
NIGHT_ROUTES_JSON = _ROOT / "data" / "night_routes.json"

# 예: postgresql+psycopg://simya:simya@localhost:5432/simya  (없으면 DB 기능만 비활성)
DATABASE_URL = os.environ.get("DATABASE_URL", "")
