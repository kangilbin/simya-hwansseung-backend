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
테이블(devices, favorites, search_history, fare_reports)은 서버 시작 시 자동 생성됩니다(개발용). 운영 배포 전에 Alembic 마이그레이션으로 전환 필요.

## API
- `POST /v1/routes/search` 출발·도착 → 택시 단독 + 버스환승안(최대 3개)
- `GET /v1/places/search?q=` 역·N버스 정류장 → 부족 시 OSM Nominatim
- `GET /health`, `GET /health/db`
- 익명 기기(회원가입 없음): `POST /v1/devices` → 토큰 발급(서버엔 해시만 저장). 아래는 `Authorization: Bearer <토큰>` 필요
  - `GET/PUT /v1/me/favorites`, `DELETE /v1/me/favorites/{id}` — 집/회사는 1개씩 덮어쓰기, 장소는 최대 20개
  - `GET/DELETE /v1/me/history` — 토큰을 붙여 검색하면 자동 기록(최근 50개 유지)
  - `POST /v1/me/fare-reports` — 실제 택시 요금 제보(좌표 ≈100m로 뭉갬)
  - `DELETE /v1/me` — 기기와 연결된 모든 데이터 삭제
- 내부 통계(비공개): `.venv/bin/python scripts/stats.py`

## 구조
`app/{core,bus,taxi,place,route}` 도메인별 수직 슬라이스. 핵심 흐름은 `app/route/search_night_route.py`.

## 한계
- 택시 요금은 직선거리×1.3 + 심야 할증 추정치(실측 보정 전)
- 하차 지점은 이름 기반 규칙(역·교차로·환승센터 등)으로 택시 잡기 쉬운 곳만 추천
- Nominatim은 초당 1회 제한 → 트래픽이 늘면 카카오 로컬/도로명주소 API로 교체
