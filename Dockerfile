FROM python:3.13-slim

# USER: 계정이 없는 uid 로 돌면 aiomysql 이 사용자 이름을 찾다가 죽는다
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TZ=Asia/Seoul USER=app
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app app
COPY scripts scripts

# data/ 에는 외부 API 호출 상한 기록이 쌓인다. 쓸 수 없으면 상한이 동작하지 않으므로 시작하지 않는다.
CMD ["sh", "-c", "test -w data || { echo 'data 폴더에 쓸 수 없습니다. .env 의 APP_UID/APP_GID 를 폴더 주인에 맞추세요.' >&2; exit 1; }; exec uvicorn app.main:app --host 0.0.0.0 --port 8000"]
