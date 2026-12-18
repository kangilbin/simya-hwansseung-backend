import os

# 테스트는 항상 메모리 SQLite. 개발용 DB 파일(data/simya.db)이나 .env 의 DB 를 건드리지 않는다.
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"
