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

## API
- `POST /v1/routes/search` 출발·도착 → 택시 단독 + 버스환승안(최대 3개)
- `GET /v1/places/search?q=` 역·N버스 정류장 → 부족 시 OSM Nominatim
- `GET /health`

## 구조
`app/{core,bus,taxi,place,route}` 도메인별 수직 슬라이스. 핵심 흐름은 `app/route/search_night_route.py`.

## 한계
- 택시 요금은 직선거리×1.3 + 심야 할증 추정치(실측 보정 전)
- 하차 지점은 이름 기반 규칙(역·교차로·환승센터 등)으로 택시 잡기 쉬운 곳만 추천
- Nominatim은 초당 1회 제한 → 트래픽이 늘면 카카오 로컬/도로명주소 API로 교체
