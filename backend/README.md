# MoveHome 백엔드 (FastAPI)

부산 전입자 정착 안내 서비스의 백엔드 기반이다. 설계서(SDD)의 계층형 구조와 COMP-02~14 책임을 기준으로 하며, 현재 단계에서 실제로 동작하는 범위는 아래 "API 현황"과 같다.

| 구성 | 위치 | 설계서 |
|---|---|---|
| REST API, 요청 검증, 공통 오류, 안전한 로깅, CORS·출처 확인 | `app/main.py`, `app/routes/`, `app/errors.py`, `app/middleware.py` | COMP-02 Backend API |
| 익명 서버 세션(생활 조건·최근 대화 5턴) | `app/sessions.py`, `app/routes/session.py` | COMP-02·03 |
| PostgreSQL 연결 풀·마이그레이션·Repository | `app/db/`, `app/repositories.py` | COMP-13 RDB Repository |
| ChromaDB 저장·Top-k 검색, RAGRetriever 인터페이스 | `app/vector_store.py` | COMP-09, COMP-14 |
| 개인정보 마스킹, 비밀번호 해시 | `app/privacy.py`, `app/security.py` | NFR-003·007, AI-REQ-03 |

## 요구 환경
- Python 3.11 이상(검증: 3.12.16), PostgreSQL 16, ChromaDB 1.5.9
- Docker·Docker Compose(권장). Docker가 없으면 아래 "Docker 없이 실행"을 쓴다.

## 설치
```bash
cd backend
python3.12 -m venv .venv            # 또는 uv venv .venv --python 3.12
.venv/bin/pip install -r requirements-dev.txt
cp .env.example .env                # POSTGRES_PASSWORD와 URL의 CHANGE_ME를 같은 무작위 값으로 바꾼다
```
`.env`, `.venv/`, `.local/`(로컬 DB 데이터)은 Git에 올라가지 않는다.

## DB 실행
**Docker Compose (저장소 루트에서)**
```bash
docker compose --env-file backend/.env up -d postgres chroma
```
PostgreSQL은 `127.0.0.1:5432`(DB `movehome`, 테스트용 `movehome_test`), ChromaDB는 `127.0.0.1:8001`에 뜬다. 데이터는 볼륨 `movehome_pgdata`, `movehome_chroma`에 남는다(`down -v`는 데이터를 지우므로 쓰지 않는다). API까지 컨테이너로 띄우려면 `--profile api up -d --build`.

**Docker 없이 실행 (macOS·Linux 개발용)**
```bash
.venv/bin/pip install -r requirements-localdb.txt   # PostgreSQL 16 실행 파일이 든 pgserver
scripts/local-services.sh start                       # PostgreSQL 127.0.0.1:5432 + ChromaDB 127.0.0.1:8001
scripts/local-services.sh status | stop
```
데이터는 `backend/.local/pgdata`, `backend/.local/chroma_db`에 남고 스크립트는 데이터를 지우지 않는다.

## 마이그레이션·서버 실행
```bash
.venv/bin/python -m app.db.migrate      # 적용하지 않은 SQL만 적용(재실행 안전, 내용이 바뀐 파일은 중단)
.venv/bin/uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000 --workers 1
```
- 상태 확인: `GET /api/health`(DB·ChromaDB, 문제 있으면 503), `GET /api/health/live`
- API 문서(개발 환경만): `http://127.0.0.1:8000/api/docs`
- 관리자 계정 만들기(비밀번호는 터미널 입력, 해시만 저장): `.venv/bin/python -m app.cli create-admin --username <아이디>`
  계정을 만들어도 관리자 로그인 API는 아직 열리지 않는다(아래 참고).

## 프론트엔드를 실제 API로 연결
```bash
cd frontend
VITE_USE_MOCK=false VITE_API_BASE_URL=http://localhost:8000 npm run dev
# 일부 기능만 실제 API: VITE_MOCK_DISABLE=session VITE_API_BASE_URL=http://localhost:8000 npm run dev
```
프론트 출처(예: `http://localhost:5173`)가 백엔드 `CORS_ORIGINS`에 있어야 한다. 세션 쿠키가 `SameSite=Lax`이므로 `localhost`와 `127.0.0.1`을 섞어 쓰면 쿠키가 전달되지 않는다.

## 설정값 (`.env`)
| 이름 | 필수 | 설명 |
|---|---|---|
| `DATABASE_URL` | 예 | PostgreSQL 연결 문자열(비밀번호 포함, 로그·오류에 출력하지 않음) |
| `POSTGRES_PASSWORD` | Docker·로컬 스크립트 | DB 초기화 비밀번호 |
| `TEST_DATABASE_URL` | 테스트 | pytest 전용 DB(개발 DB와 분리) |
| `CHROMA_HOST`·`CHROMA_PORT` | 예(서버 모드) | ChromaDB HTTP 서버. 비우고 `CHROMA_PERSIST_DIR`를 주면 내장 영속 모드 |
| `CORS_ORIGINS` | 예 | 허용할 프론트 출처(쉼표 구분, 와일드카드 불가) |
| `SESSION_COOKIE_SECURE` | 운영 필수 | HTTPS 운영에서 `true`(운영 환경에서 false면 시작하지 않음) |
| `SESSION_IDLE_MINUTES` | 아니요 | 세션 미사용 만료(기본 30) |
| `APP_ENV`, `LOG_LEVEL` | 아니요 | `production`이면 API 문서 비활성 |

다음 연동 단계에서 필요한 API Key(현재 코드에서 읽지 않음): LLM/VLM API Key, 임베딩 API Key, 공공데이터포털 서비스키, NEIS 교육정보 개방 포털 인증키, 카카오 REST API 키(서버용). 카카오맵 JavaScript 키는 프론트용 공개 키로 별도 관리한다.

## 테스트
```bash
.venv/bin/python -m pytest -q
# ChromaDB HTTP 서버 테스트까지: CHROMA_TEST_HOST=127.0.0.1 CHROMA_TEST_PORT=8001 .venv/bin/python -m pytest -q
```
DB 테스트는 `TEST_DATABASE_URL`의 DB에 임시 스키마를 만들어 쓰고 끝나면 그 스키마만 지운다. 설정이 없으면 건너뛰며 CI는 `REQUIRE_DB_TESTS=1`로 실패 처리한다. 모든 테스트 값은 합성 데이터다. GitHub Actions(`.github/workflows/ci.yml`)가 PR마다 프론트 빌드·린트와 백엔드 테스트(PostgreSQL·ChromaDB 서비스 컨테이너)를 실행한다.

## API 현황
| 경로 | 상태 |
|---|---|
| `POST/DELETE /api/session`, `GET/PUT/DELETE /api/session/conditions` | 구현(서버 세션) |
| `GET /api/health`, `GET /api/health/live` | 구현 |
| `/api/admin/*` | 관리자 인증 구현 전이라 항상 403 `FORBIDDEN`(Mock 인증·클라이언트 표시를 신뢰하지 않음) |
| `/api/chat`, `/api/chat/image`, `/api/neighborhoods/recommend`, `/api/neighborhoods/compare`, `/api/locations/suggest`, `/api/benefits`, `/api/benefits/{id}`, `/api/schools/search`, `/api/data-sources`, `/api/feedback` | 미구현: 501 `NOT_IMPLEMENTED`(가짜 데이터·성공 응답 없음, 요청 본문을 읽지 않음) |

오류 응답은 항상 `{code, message, retryable}`이며 메시지는 코드별 고정 문구다(요청 값을 되돌려주지 않음). 검증 실패는 400 `INVALID_INPUT`.

## 세션 정책
- 일반 사용자는 회원가입 없이 무작위 토큰 쿠키(HttpOnly, SameSite=Lax, Path=/api, 만료일 없는 세션 쿠키)로 구분한다. 서버는 토큰의 SHA-256 값만 보관한다.
- 쿠키 이름은 세션마다 다르다(`mh_sid_<공개 식별자>`, 식별자는 토큰에서 정해지며 토큰을 알아낼 수 없다). 응답은 자기 요청에 실린 끝난 세션의 쿠키만 이름으로 지우므로, 늦게 도착한 응답이 새 세션의 쿠키를 지우지 않는다. (팀 최종 합의 전)
- 새 세션은 `POST /api/session`(204, 개인정보 없음, 멱등)으로만 만든다. `PUT /api/session/conditions`는 살아 있는 세션에만 저장하고, 없으면 401 `SESSION_EXPIRED`다. 종료 전에 보낸 저장이 늦게 도착해도, 종료 표시가 정리되거나 서버가 재시작돼도 지운 조건을 되살리지 않는다. (팀 최종 합의 전)
- 생활 조건과 최근 대화 5턴(구조만, AI 연동 단계에서 사용)은 **이 프로세스 메모리에만** 있다. DB·파일·로그에 쓰지 않는다. 사진 원본·인식 원문은 대화 맥락에 넣을 수 없다(텍스트만, 번호 형식 마스킹).
- 마지막 활동(세션 쿠키가 붙은 API 요청) 뒤 30분이 지나면 만료되어 데이터가 메모리에서 삭제된다. 요청 시 즉시 확인하고 60초마다 정리 작업이 돈다. 만료된 토큰은 데이터 없이 24시간 동안 "만료됨"만 기억해 `401 SESSION_EXPIRED`로 알린다.
- 브라우저 새로고침: 쿠키가 남아 있으므로 30분 안에는 저장한 조건을 다시 불러온다. 브라우저를 닫으면 쿠키가 사라진다.
- 서버 재시작: 모든 세션이 사라진다(의도된 동작). 프론트는 조건이 없는 것으로 표시한다.
- **다중 워커·다중 서버 제약**: 세션이 프로세스 메모리에 있으므로 반드시 `--workers 1`, 서버 1대로 실행한다. 확장하려면 Redis 등 TTL 저장소로 바꿔야 한다.

## 보안·로그
- 로그에는 방법·경로 템플릿·상태·처리 시간·오류 코드만 남긴다. 질의 원문, 주소, 생활 조건, 이미지, 쿼리 문자열, 쿠키·세션 토큰, 비밀번호, API Key는 남기지 않는다(uvicorn 접근 로그 비활성).
- 상태 변경 요청(POST·PUT·DELETE)은 허용한 출처만 받는다(Origin 확인, SameSite=Lax 쿠키와 함께 CSRF 방어). 본문은 JSON 64KB, multipart 11MB로 제한한다.
- 모든 SQL은 매개변수 바인딩만 쓴다. 관리자 비밀번호는 scrypt 해시만 저장한다.
- 응답에 `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`를 붙인다. 운영에서는 HTTPS와 `SESSION_COOKIE_SECURE=true`가 필요하다.

## 오픈소스 라이선스(주요 의존성)
FastAPI(MIT), Starlette(BSD-3-Clause), Uvicorn(BSD-3-Clause), Pydantic·pydantic-settings(MIT), psycopg·psycopg-pool(LGPL-3.0), ChromaDB(Apache-2.0), PostgreSQL(PostgreSQL License), pytest(MIT), HTTPX(BSD-3-Clause). pgserver는 로컬 개발 전용(배포·CI 미사용)이며 패키지 메타데이터에 라이선스 표기가 없어 팀 확인이 필요하다.
