# MoveHome API 이미지(linux/amd64·arm64 공통). 세션이 프로세스 메모리에 있으므로 워커는 1개로 실행한다.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    ANONYMIZED_TELEMETRY=FALSE

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app
RUN useradd --create-home --uid 10001 movehome
USER movehome

EXPOSE 8000
# 시작할 때 마이그레이션을 적용한다(이미 적용한 파일은 건너뛴다).
CMD ["sh", "-c", "python -m app.db.migrate && exec uvicorn app.main:create_app --factory --host 0.0.0.0 --port 8000 --workers 1"]
