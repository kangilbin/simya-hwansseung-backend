# 심야환승 backend

막차 이후 심야버스(N버스)로 최대한 가고 남은 구간만 택시로 잇는 경로를 계산하는 FastAPI 서버.
앱: 별도 저장소 `simya-hwansseung-mobile` (`mobile/`).

## 실행
```bash
uv venv .venv --python 3.13 && uv pip install -p .venv/bin/python -r requirements.txt
cp .env.example .env        # TAGO_SERVICE_KEY, DATABASE_URL 입력 (커밋 금지)
.venv/bin/python scripts/sync_seoul_night_routes.py   # data/night_routes.json 생성 (없으면 샘플로 동작)
.venv/bin/uvicorn app.main:app --reload --host 0.0.0.0   # :8000
.venv/bin/pytest
```
서울시 `노선정보조회 서비스` 활용신청이 필요합니다(data.go.kr, 무료).

## DB (MariaDB)
노선·정류장·순번은 MariaDB 가 원본이고, 서버가 시작할 때 메모리에 올려 검색합니다(노선 검색 시 DB 조회 없음).

1. 스키마 만들기(한 번). 테이블은 서버나 스크립트가 처음 연결할 때 자동으로 만듭니다.
   ```sql
   CREATE DATABASE NIGHT_HOP CHARACTER SET utf8mb4;
   GRANT ALL PRIVILEGES ON `NIGHT\_HOP`.* TO '사용자'@'%';
   ```
2. `.env` 의 `DATABASE_URL` 에 접속 주소를 적습니다. 값은 `.env` 에만 둡니다.
3. 기존 SQLite 데이터 옮기기
   ```bash
   .venv/bin/python scripts/copy_db.py ~/Downloads/data/simya.db
   ```
   대상에 이미 데이터가 있으면 멈춥니다. `--replace` 를 붙이면 바꿔 넣되 사람이 지정한 거점은 남깁니다.

- 갱신 스크립트는 반영 전에 DB 를 `data/backups/simya-….db`(SQLite 파일)로 떠 둡니다. 되돌리기: `scripts/copy_db.py data/backups/파일 --replace` 후 서버 재시작
- `DATABASE_URL` 이 없으면 `data/simya.db`(SQLite)를 씁니다. 테스트는 항상 메모리 SQLite 입니다.
- `GET /health/db`, `GET /v1/stops/nearby?lat=&lng=&radius_m=`

## 도커 배포
서버에 떠 있는 `mariadb` 컨테이너를 그대로 쓰고, 컴포즈에는 API 와 월간 갱신(scheduler)만 있습니다. API 컨테이너를 같은 도커 네트워크에 붙여 컨테이너 이름으로 접속합니다.

이미지는 Jenkins 가 이 저장소를 받아 `night-hop:latest` 로 만들고, 실행은 서버에서 직접 합니다. 서버의 실행 폴더에는 `docker-compose.yml`, `.env`, `data/` 만 있으면 됩니다.

서버 `.env` 에 적을 것
- `DATABASE_URL="mysql+aiomysql://사용자:비밀번호@mariadb:3306/NIGHT_HOP"` (끝의 DB 이름까지)
- `DB_NETWORK=` 아래 명령에 나온 네트워크 이름
  ```bash
  docker inspect mariadb -f '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}'
  ```
  `bridge` 만 나오면 이름으로 접속할 수 없는 기본 네트워크입니다. `docker network create db-net && docker network connect db-net mariadb` 로 하나 만들어 붙이고 `db-net` 을 적습니다(컨테이너 재시작 없음).
- `ADMIN_TOKEN=` `openssl rand -hex 24` 로 만든 값. 갱신한 데이터를 API 에 바로 반영할 때 씁니다.

```bash
mkdir -p data                     # 이전 data/ 폴더를 통째로 복사. subway_stations.csv 가 없으면 월간 갱신이 돌지 않는다
docker compose run --rm api python scripts/copy_db.py data/simya.db   # DB 가 비어 있을 때만. 옮길 파일을 data/ 에 둔다
docker compose up -d
curl http://127.0.0.1:8000/health/db
```
- 새 버전 배포: Jenkins 빌드가 끝나면 `docker compose up -d`. 이미지가 바뀐 컨테이너만 다시 만듭니다.
- 되돌리기: `docker tag night-hop:빌드번호 night-hop:latest` 후 `docker compose up -d`
- Jenkins 없이 만들 때: 저장소에서 `docker build -t night-hop:latest .`
- API 는 기본으로 서버 안(127.0.0.1)에서만 열립니다(`API_HOST`, `API_PORT` 로 변경). 서버에서 `tailscale serve --bg 8000` 을 실행하면 같은 tailnet 의 기기에서 HTTPS 주소로 접속할 수 있습니다.
- 월간 갱신도 함께 켜집니다. 매달 1일(휴일이면 다음 평일) 11시에 돌고, 이번 달 갱신이 안 돼 있으면 평일 05시 이후에는 켜자마자 시작합니다. 기록: `docker compose logs scheduler`. API 만 켜려면 `docker compose up -d api`

### 나중에 다른 data/ 로 통째로 바꾸기
새 `data/` 파일들을 서버의 `data/` 에 덮어쓴 뒤 실행합니다. DB 의 노선·정류장이 새 `simya.db` 내용으로 바뀌고(합쳐지지 않음), 사람이 지정한 거점은 남습니다.
```bash
docker compose stop scheduler     # 갱신과 겹치지 않게
docker compose run --rm api python scripts/copy_db.py data/simya.db --replace
docker compose restart api
docker compose start scheduler
```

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

## 심야·공휴일 상태로 시험하기

```
FAKE_NOW=2027-01-01T23:30 .venv/bin/uvicorn app.main:app --port 8000
```

서버가 '지금'을 이 시각(KST)으로 칩니다. 앱은 그대로 쓰면 됩니다. 이때는 실시간 도착을 붙이지 않고 시간표로만 안내하며, 앱 상단의 시계는 기기의 실제 시각입니다. 시험이 끝나면 `FAKE_NOW` 없이 다시 켭니다.
USB 로 연결한 기기는 다시 꽂을 때마다 `adb reverse tcp:8000 tcp:8000` 을 다시 실행해야 합니다.

## 데이터 자동 갱신

```
.venv/bin/python scripts/scheduler.py --server http://127.0.0.1:8000
```

API 서버와 별도 프로세스로 켜 두면 매달 1일(주말·공휴일이면 그 뒤 첫 평일)에 서울 버스·경기 버스·지하철을 갱신한다. `--status` 로 이번 달 남은 작업을 볼 수 있다. 기록은 `data/scheduler.log`.

경의중앙선·경강선은 지하철 API 에 없어 KRIC 파일에서 받는다. 새 파일이 올라오면(반기) `.venv/bin/python scripts/import_kric.py` 후 `scripts/refresh_subway.py` 를 실행한다.
