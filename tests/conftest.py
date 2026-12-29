import os

import pytest

# 테스트는 항상 메모리 SQLite. 개발용 DB 파일(data/simya.db)이나 .env 의 DB 를 건드리지 않는다.
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"
os.environ["MONTHLY_REFRESH"] = "0"

from app.core import config  # noqa: E402  (DATABASE_URL 을 정한 뒤에 읽어야 한다)


@pytest.fixture(autouse=True)
def no_real_seoul_calls(tmp_path, monkeypatch):
    """테스트는 공공데이터 API 를 부르지 않는다(키를 비운다). 필요한 테스트는 키를 넣고 httpx 를 대신한다."""
    from app.bus import arrival
    monkeypatch.setattr(config, "SERVICE_KEY", "")
    monkeypatch.setattr(config, "SEOUL_TIMES_FILE", tmp_path / "seoul_times.json")
    arrival._cache.clear()
    arrival._failed.clear()
    arrival._windows.clear()
