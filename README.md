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

## DB (SQLite 파일, 설치·서버 불필요)
노선·정류장·순번은 `data/simya.db`(SQLite)가 원본이고, 서버가 시작할 때 메모리에 올려 검색합니다(검색 시 DB·외부 API 호출 없음, 약 5ms).
```bash
cp .env.example .env                                            # TAGO_SERVICE_KEY 입력 (DATABASE_URL 은 비워 두면 SQLite)
.venv/bin/python scripts/sync_seoul_night_routes.py             # 서울시 API → DB 적재 (노선·정류장·첫차막차·배차간격)
.venv/bin/python scripts/sync_seoul_night_routes.py --from-json # 이미 받은 data/night_routes.json 을 DB 로 (API 호출 없음)
.venv/bin/python scripts/tag_hubs.py --subway-csv 역사.csv       # 택시 거점 자동 태깅 (--dry-run 으로 시험)
```
- `GET /health/db`, `GET /v1/stops/nearby?lat=&lng=&radius_m=` (위경도 범위 → 거리 계산, 확장 불필요)
- DB 파일은 git 에 올리지 않습니다. 공공데이터라 스크립트로 언제든 다시 만들 수 있습니다.
- **PostgreSQL 로 옮길 때**(정류장이 수만 개 이상, 사용자 데이터 저장, 서버 여러 대): PostgreSQL 을 준비하고 `.env` 에 `DATABASE_URL=postgresql+psycopg://사용자:비번@호스트:포트/DB` 를 설정한다. 코드 변경은 필요 없고, 반경 검색이 무거워지면 PostGIS 로 교체한다. 기본은 SQLite 파일이라 지금은 필요 없다.

### 택시 거점 판별 (우선순위)
1. `is_major_hub` / `hub_note` — **사람이 직접 지정**(최우선, 어떤 스크립트도 덮어쓰지 않음)
   `UPDATE bus_stops SET is_major_hub=false WHERE name LIKE '%OO%';` 후 서버 재시작
2. `auto_hub` / `auto_note` — `scripts/tag_hubs.py` 가 ①지하철역 반경 300m(전국도시철도역사정보표준데이터 CSV) ②이름 키워드 ③정차 노선 수(N버스만 있을 땐 3, 전체 버스면 8)로 자동 태깅
3. 태깅 전이면 이름 규칙으로 판단

## API
- `POST /v1/routes/search` 출발·도착 → 택시 단독 + 버스환승안(최대 3개)
- `GET /v1/places/search?q=` 역·N버스 정류장 → 부족 시 OSM Nominatim
- `GET /health`, `GET /health/db`

## 개인정보 원칙
즐겨찾기·검색 기록은 **앱(기기) 안에만 저장**합니다. 서버 DB에는 사용자 데이터가 없고 버스 노선·정류장 같은 공공 데이터만 있습니다.

## 구조
`app/{core,bus,taxi,place,route}` 도메인별 수직 슬라이스. 핵심 흐름은 `app/route/search_night_route.py`.

## 한계
- 택시 요금은 직선거리×1.3 + 심야 할증 추정치(실측 보정 전)
- 하차 지점은 이름 기반 규칙(역·교차로·환승센터 등)으로 택시 잡기 쉬운 곳만 추천
- Nominatim은 초당 1회 제한 → 트래픽이 늘면 카카오 로컬/도로명주소 API로 교체

## 데이터 자동 갱신

```
.venv/bin/python scripts/scheduler.py --server http://127.0.0.1:8000
```

API 서버와 별도 프로세스로 켜 두면 매달 1일(주말·공휴일이면 그 뒤 첫 평일)에 서울 버스·경기 버스·지하철을 갱신한다. `--status` 로 이번 달 남은 작업을 볼 수 있다. 기록은 `data/scheduler.log`.

경의중앙선·경강선은 지하철 API 에 없어 KRIC 파일에서 받는다. 새 파일이 올라오면(반기) `.venv/bin/python scripts/import_kric.py` 후 `scripts/refresh_subway.py` 를 실행한다.
