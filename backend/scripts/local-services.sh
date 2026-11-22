#!/usr/bin/env bash
# Docker 없이 로컬에서 PostgreSQL 16과 ChromaDB를 실행하는 개발용 스크립트(macOS·Linux).
#   PostgreSQL: pip 패키지 pgserver에 들어 있는 PostgreSQL 실행 파일(initdb·pg_ctl)을 사용한다.
#   ChromaDB  : chromadb 패키지의 `chroma run` 서버를 사용한다.
# 데이터는 backend/.local/ (Git 제외)에 남고, 이 스크립트는 데이터를 지우지 않는다.
# 사용: scripts/local-services.sh start|stop|status   (backend/.env의 POSTGRES_PASSWORD 필요)
set -euo pipefail
cd "$(dirname "$0")/.."

PY=.venv/bin/python
LOCAL="$(pwd)/.local"
PGDATA="$LOCAL/pgdata"
PG_PORT="${LOCAL_PG_PORT:-5432}"
CHROMA_PORT="${LOCAL_CHROMA_PORT:-8001}"
CHROMA_PID="$LOCAL/chroma.pid"

[ -x "$PY" ] || { echo "backend/.venv가 없습니다. README의 설치 절차를 먼저 실행하세요." >&2; exit 1; }
PGBIN="$("$PY" -c 'import os,pgserver;print(os.path.join(os.path.dirname(pgserver.__file__),"pginstall","bin"))' 2>/dev/null)" || {
  echo "pgserver 패키지가 없습니다: .venv/bin/python -m pip install pgserver" >&2; exit 1; }

password() {
  [ -f .env ] || { echo "backend/.env가 없습니다(.env.example 참고)." >&2; exit 1; }
  local value
  value="$(grep -E '^POSTGRES_PASSWORD=' .env | head -1 | cut -d= -f2-)"
  [ -n "$value" ] || { echo "backend/.env에 POSTGRES_PASSWORD를 설정하세요." >&2; exit 1; }
  printf '%s' "$value"
}

pg_running() { "$PGBIN/pg_ctl" -D "$PGDATA" status >/dev/null 2>&1; }
chroma_running() { [ -f "$CHROMA_PID" ] && kill -0 "$(cat "$CHROMA_PID")" 2>/dev/null; }

ensure_db() {
  local name="$1" pw="$2"
  if [ "$(PGPASSWORD="$pw" "$PGBIN/psql" -h 127.0.0.1 -p "$PG_PORT" -U movehome -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname = '$name'")" != "1" ]; then
    PGPASSWORD="$pw" "$PGBIN/createdb" -h 127.0.0.1 -p "$PG_PORT" -U movehome "$name"
    echo "데이터베이스 생성: $name"
  fi
}

start() {
  mkdir -p "$LOCAL"
  local pw; pw="$(password)"
  if [ ! -f "$PGDATA/PG_VERSION" ]; then
    local pwfile; pwfile="$(mktemp)"; chmod 600 "$pwfile"; printf '%s' "$pw" > "$pwfile"
    "$PGBIN/initdb" -D "$PGDATA" -U movehome --auth=scram-sha-256 --pwfile="$pwfile" -E UTF8 --locale=C >/dev/null
    rm -f "$pwfile"
    echo "PostgreSQL 데이터 디렉터리 초기화: $PGDATA"
  fi
  if pg_running; then echo "PostgreSQL 이미 실행 중"; else
    "$PGBIN/pg_ctl" -D "$PGDATA" -l "$LOCAL/postgres.log" -w \
      -o "-p $PG_PORT -c listen_addresses=127.0.0.1 -k $LOCAL" start >/dev/null
    echo "PostgreSQL 시작: 127.0.0.1:$PG_PORT"
  fi
  ensure_db movehome "$pw"
  ensure_db movehome_test "$pw"

  if chroma_running; then echo "ChromaDB 이미 실행 중"; else
    ANONYMIZED_TELEMETRY=FALSE nohup .venv/bin/chroma run --path "$LOCAL/chroma_db" --host 127.0.0.1 --port "$CHROMA_PORT" >>"$LOCAL/chroma.log" 2>&1 &
    echo $! > "$CHROMA_PID"
    for _ in $(seq 1 30); do
      curl -fsS "http://127.0.0.1:$CHROMA_PORT/api/v2/heartbeat" >/dev/null 2>&1 && break
      sleep 0.5
    done
    curl -fsS "http://127.0.0.1:$CHROMA_PORT/api/v2/heartbeat" >/dev/null 2>&1 \
      && echo "ChromaDB 시작: 127.0.0.1:$CHROMA_PORT" || { echo "ChromaDB 시작 실패($LOCAL/chroma.log 확인)" >&2; exit 1; }
  fi
}

stop() {
  if pg_running; then "$PGBIN/pg_ctl" -D "$PGDATA" -m fast -w stop >/dev/null; echo "PostgreSQL 중지"; fi
  if chroma_running; then kill "$(cat "$CHROMA_PID")"; rm -f "$CHROMA_PID"; echo "ChromaDB 중지"; fi
}

status() {
  pg_running && echo "PostgreSQL: 실행 중(127.0.0.1:$PG_PORT)" || echo "PostgreSQL: 중지"
  chroma_running && echo "ChromaDB: 실행 중(127.0.0.1:$CHROMA_PORT)" || echo "ChromaDB: 중지"
}

case "${1:-}" in
  start) start ;;
  stop) stop ;;
  status) status ;;
  *) echo "사용법: $0 start|stop|status" >&2; exit 2 ;;
esac
