# 심야환승 backend

막차 이후 심야버스(N버스)로 최대한 가고 남은 구간만 택시로 잇는 경로를 계산하는 FastAPI 서버.
앱: 별도 저장소 `simya-hwansseung-mobile` (`mobile/`).

## 실행
```bash
uv venv .venv --python 3.13 && uv pip install -p .venv/bin/python -r requirements.txt
cp .env.example .env        # TAGO_SERVICE_KEY 입력 (커밋 금지)
.venv/bin/python scripts/sync_seoul_night_routes.py   # data/night_routes.json 생성 (없으면 샘플로 동작)
.venv/bin/uvicorn app.main:app --reload --host 0.0.0.0   # :8000
.venv/bin/pytest
```
서울시 `노선정보조회 서비스` 활용신청이 필요합니다(data.go.kr, 무료).

## DB (PostgreSQL, 로컬 Docker)
`.env` 의 `DATABASE_URL` 을 설정하면 연결됩니다. 없으면 DB 없이 동작합니다(현재 조회 API는 DB 불필요).
```bash
docker compose up -d                       # 호스트 5433 포트
curl localhost:8000/health/db              # {"configured":true,"ok":true}
```
테이블(fare_reports)은 서버 시작 시 자동 생성됩니다(개발용). 운영 배포 전에 Alembic 마이그레이션으로 전환 필요.

## API
- `POST /v1/routes/search` 출발·도착 → 택시 단독 + 버스환승안(최대 3개)
- `GET /v1/places/search?q=` 역·N버스 정류장 → 부족 시 OSM Nominatim
- `GET /health`, `GET /health/db`
- `POST /v1/fare-reports` 실제 택시 요금 제보(익명·IP당 시간당 10건·좌표 ≈100m로 뭉갬). 요금 추정 보정용
- 내부 통계(비공개): `.venv/bin/python scripts/stats.py`

## 개인정보 원칙
즐겨찾기·검색 기록은 **앱(기기) 안에만 저장**하고 서버로 보내지 않습니다. 서버 DB는 익명 요금 제보만 저장합니다(사용자 식별 정보 없음).

## 구조
`app/{core,bus,taxi,place,route}` 도메인별 수직 슬라이스. 핵심 흐름은 `app/route/search_night_route.py`.

## 한계
- 택시 요금은 직선거리×1.3 + 심야 할증 추정치(실측 보정 전)
- 하차 지점은 이름 기반 규칙(역·교차로·환승센터 등)으로 택시 잡기 쉬운 곳만 추천
- Nominatim은 초당 1회 제한 → 트래픽이 늘면 카카오 로컬/도로명주소 API로 교체
