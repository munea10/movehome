# MoveHome 백엔드 (FastAPI)

부산 전입자 정착 안내 서비스의 백엔드 기반이다. 설계서(SDD)의 계층형 구조와 COMP-02~14 책임을 기준으로 하며, 현재 단계에서 실제로 동작하는 범위는 아래 "API 현황"과 같다.

| 구성 | 위치 | 설계서 |
|---|---|---|
| REST API, 요청 검증, 공통 오류, 안전한 로깅, CORS·출처 확인 | `app/main.py`, `app/routes/`, `app/errors.py`, `app/middleware.py` | COMP-02 Backend API |
| 익명 서버 세션(생활 조건·최근 대화 5턴) | `app/sessions.py`, `app/routes/session.py` | COMP-02·03 |
| PostgreSQL 연결 풀·마이그레이션·Repository | `app/db/`, `app/repositories.py` | COMP-13 RDB Repository |
| 공공데이터 수집·정제·적재(DATA-01) | `app/collectors/`, `app/cli.py` | COMP-11 DataCollector |
| 정착 안내 문서 수집·분할·색인 | `app/collectors/documents.py`, `app/chunking.py`, `app/rag_index.py` | COMP-11·14 |
| 로컬 임베딩, AI 제공자, 상담 흐름·근거 확인 | `app/embeddings.py`, `app/ai.py`, `app/chat.py`, `app/grounding.py` | COMP-03·04·09·12 |
| 혜택 목록·상세, 데이터 출처 | `app/routes/benefits.py`, `app/routes/data_sources.py` | COMP-05 BenefitService |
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
| `DATA_GO_KR_SERVICE_KEY` | 수집할 때 | 공공데이터포털 일반 인증키. 수집 명령에서만 쓰며 로그·오류·응답에 출력하지 않음 |
| `GROQ_API_KEY` | 상담 | GroqCloud 무료 플랜 키. 없으면 상담만 503 `AI_UNAVAILABLE`이고 다른 기능은 동작 |
| `AI_TEXT_MODEL`, `AI_INTENT_MODEL`, `AI_REASONING_EFFORT`, `AI_BASE_URL` | 아니요 | 모델·제공자 교체용(기본 `qwen/qwen3.8-27b`, 추론 `none`) |
| `AI_ZERO_RETENTION_CONFIRMED` | 운영 | Groq Zero Data Retention을 사람이 확인했을 때만 `true`. 운영에서는 아니면 상담을 열지 않음 |
| `EMBEDDING_DIR`, `RAG_TOP_K`, `RAG_MIN_SCORE` | 아니요 | 로컬 모델 위치(Git 제외), 검색 개수(4), 유사도 기준(0.86) |
| `NEIS_API_KEY` | 학교 수집할 때 | NEIS 교육정보 개방 포털 인증키(DATA-05). 없으면 샘플 5건만 나오므로 수집하지 않음 |
| `KAKAO_LOCAL_ENABLED`·`KAKAO_REST_API_KEY` | 지도 조회할 때 | 카카오 로컬 REST API(DATA-06, 서버 전용 키). 기본 false면 호출하지 않음 |
| `KAKAO_DAILY_CALL_LIMIT`·`KAKAO_CACHE_TTL_S` | 아니요 | 하루 요청 상한(기본 1000, 재시도 포함), 메모리 캐시 시간(기본·최대 86400초) |
| `APP_ENV`, `LOG_LEVEL` | 아니요 | `production`이면 API 문서 비활성 |

카카오맵 JavaScript 키는 프론트용 공개 키(`frontend/.env`의 `VITE_KAKAO_MAP_JS_KEY`)로 별도 관리하며, REST API 키를 프론트에 넣지 않는다.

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
| `POST /api/benefits`, `GET /api/benefits/{id}` | 구현(수집한 DATA-01만 조회). 한 번도 수집하지 않았으면 503 `SERVICE_UNAVAILABLE` |
| `POST /api/chat` | 구현(정착 상담 RAG·혜택 정형 조회). 본문 `{query, history?}`, 동네·학교·기타는 `noEvidence`. 미합의 계약 포함 |
| `GET /api/data-sources` | 구현(DATA-01~07과 SUPP-01, 실제 수집 상태 표시) |
| `/api/admin/*` | 관리자 인증 구현 전이라 항상 403 `FORBIDDEN`(Mock 인증·클라이언트 표시를 신뢰하지 않음) |
| `POST /api/schools/search` | 구현(FR-015·016). 본문 `{query, radiusM: 2000\|5000}`. 위치는 도시철도역 이름 → 학교 이름 → 행정동 이름 → 카카오 주소 변환(켜져 있을 때만) 순. 검증 좌표가 있는 운영 초·중·고만, 직선거리순, 개교 예정·좌표 없음·주소 바뀐 좌표·재검토 좌표 제외, `coverage`로 위치 미확인 학교 수 안내. 학교 자료 미수집 503 `DATA_UNAVAILABLE`, 위치를 정할 수 없고 주소 변환도 못 쓰면 503 `GEOCODER_UNAVAILABLE`(임의 좌표 없음), 못 찾으면 200 `locationFound:false` |
| `POST /api/neighborhoods/recommend`, `POST /api/neighborhoods/compare` | 구현(FR-007·008·009, COMP-06). 점수 공식은 임시 정책(`app/neighborhoods.py` 참고). 행정동 목록·대표 좌표가 없으면 503 `DATA_UNAVAILABLE`(이 브랜치는 아직 없음). 일부 근거(전월세·역·시설)가 없으면 결과와 함께 `coverage.complete=false`·`missing`·`notes` |
| `POST /api/chat/image` | 구현(FR-012~014). 입력 검증·배출 안내는 동작, 외부 VLM은 로컬 비식별화·ZDR 확인 전까지 차단(503 `IMAGE_ANALYSIS_UNAVAILABLE`) |
| `POST /api/feedback` | 구현(FR-019). 서버가 서명한 답변 ID만, 처음 의견만 저장, 개인 식별 정보 없음 |
| `/api/locations/suggest` | 미구현: 501 `NOT_IMPLEMENTED`(가짜 데이터·성공 응답 없음, 요청 본문을 읽지 않음) |

오류 응답은 항상 `{code, message, retryable}`이며 메시지는 코드별 고정 문구다(요청 값을 되돌려주지 않음). 검증 실패는 400 `INVALID_INPUT`.

운영 차단(DATA-05·06 잔여 결함 해결 전): `APP_ENV=production`이면 카카오 REST(주소 변환·시설 검색)를 쓰지 않고(`MAP_BLOCKED`), `collect schools`·`collect school-locations`도 실행하지 않는다. 학교 조회는 이미 검증된 좌표와 역·학교·행정동 이름으로만 위치를 정한다.

## 공공데이터 수집 (DATA-01 공공서비스 혜택)
1. [공공데이터포털 15113968](https://www.data.go.kr/data/15113968/openapi.do)에 로그인해 활용신청(무료, 자동승인)하고 마이페이지에서 일반 인증키를 확인한다.
2. `backend/.env`에 `DATA_GO_KR_SERVICE_KEY=인증키`를 넣는다(Encoding·Decoding 중 아무거나, 따옴표 없이). 커밋·공유하지 않는다.
3. 마이그레이션 후 수집한다. 여러 번 실행해도 안전하며 주 1회 예약 실행에도 같은 명령을 쓴다.
```bash
.venv/bin/python -m app.db.migrate
.venv/bin/python -m app.cli collect benefits --dry-run   # 저장하지 않고 건수·기관·구분 값만 확인
.venv/bin/python -m app.cli collect benefits             # 실제 적재(종료 코드: 성공 0, 실패 1, 설정 없음 2)
```
- 공식 명세: `GET https://api.odcloud.kr/api/gov24/v3/{serviceList,serviceDetail,supportConditions}`(page, perPage, serviceKey). 이용허락범위 제한 없음, 개발계정 하루 10,000회(2026-11-25 확인).
- 소관기관명이 `부산광역시` 또는 `부산광역시 <구·군>`인 서비스만 적재한다. 산하 기관·교육청이나 시 이름이 없는 구·군은 추정하지 않고 "소관 판별 보류"로 건수만 보고한다.
- 자격·금액·기한은 원문 그대로 저장한다. 대상연령(JA0110·0111)과 가구상황(JA04xx)에서 확인되는 코드만 저장하고, 비어 있으면 제한 없음·미확인으로 보아 목록에서 제외하지 않는다.
- 세 목록이 완전하고 서로 맞을 때만 한 트랜잭션으로 반영한다. 페이지 간 전체 건수 변화, 행 수 불일치, 중복·빈 ID, 부산 소관 행이 한 목록에라도 없거나 목록·상세의 소관(부산시·구·군)이 다름, 명세 항목 이름 누락, 명세와 다른 자료형(문자 항목의 객체·배열·숫자, 연령의 문자열·불리언 등), 같은 항목이 절반 넘게 비어 있음이면 실패다(`SOURCE_CHANGED`·`SOURCE_PARTIAL`·`SOURCE_INCOMPLETE`·`SOURCE_BAD_TYPE`). 빈 결과·건수 급감(기존의 절반 미만)·형식 오류 20% 초과도 반영하지 않는다. 실패하면 기존 데이터·활성 상태·최근 수집일을 유지하므로 나중에 다시 실행한다. 행이 있고 값만 비어 있으면 원천에서 실제로 빈 것으로 보고 반영한다. 더 이상 제공되지 않는 서비스는 지우지 않고 조회에서만 제외한다.
- 대상연령이 없는 혜택은 목록에 `※ 연령 조건 확인 필요`, 종료일이 명확히 지난 회차는 `※ 접수 기간 지남(날짜까지)`을 붙이고 뒤에 보여 준다(한국 날짜 기준, 상시·불명확·날짜 역전은 판단하지 않음). 저장된 원문은 바꾸지 않는다.
- 결과 건수와 실패 코드는 `collection_jobs`(stats, failure_code)에 남는다. 요청 URL·인증키·응답 원문은 남기지 않는다.

## 공공데이터 수집 (DATA-02 아파트 전월세 실거래가)
1. [공공데이터포털 15126474](https://www.data.go.kr/data/15126474/openapi.do)에서 **이 API를 따로** 활용신청한다(무료, 자동승인). DATA-01과 같은 일반 인증키를 쓰지만 API마다 신청이 필요하다.
2. 마이그레이션(0005) 후 계획 → 확인 → 적재 순서로 실행한다. 월 1회 같은 명령을 다시 실행한다.
```bash
.venv/bin/python -m app.cli collect rent --plan                                  # 예상 호출 수만(외부 호출 없음)
.venv/bin/python -m app.cli collect rent --dry-run --districts 26110 --months 1  # 최소 범위 확인, 저장하지 않음
.venv/bin/python -m app.cli collect rent                                         # 16개 구·군 × 최근 12개월 적재
```
- 요청(공식 기술문서, 서비스 시작 2024-07-17): HTTPS `GET https://apis.data.go.kr/1613000/RTMSDataSvcAptRent/getRTMSDataSvcAptRent`(serviceKey 필수·URL Encode, LAWD_CD 필수=법정동코드 앞 5자리, DEAL_YMD 필수=계약 연월, pageNo·numOfRows 선택). XML, 정상 `resultCode` 000. 원천 갱신 일 1회, 최대 30 TPS, 개발계정 트래픽 10,000. 페이지당 최대 건수는 문서에 규정이 없어 1,000을 요청하되 서버가 돌려준 numOfRows·totalCount·행 수로만 완전성을 판단한다. 인증키가 들어가므로 HTTPS만 허용한다(평문 http 주소는 거부).
- 항목(공식 기술문서와 대조): 필수 `sggCd, umdNm, aptNm, dealYear, dealMonth, dealDay, deposit(만원), monthlyRent(만원)`. 선택(빈 문자열·누락 허용) `jibun, excluUseAr(㎡, 소수), floor, buildYear, contractTerm, contractType, useRRRight, preDeposit, preMonthlyRent, aptSeq` 등. 도로명 항목은 저장하지 않는다. 이름은 `app/collectors/rent.py`의 `FIELD` 한 곳에 있다. 실제 정상 응답으로는 아직 확인하지 못했다(2026-11-28 HTTPS 호출 모두 04).
- 범위: 수집일이 속한 달의 **직전 달까지 12개 달**. 신고가 늦게 들어오므로 매번 12개 달을 모두 다시 받는다. 예상 호출은 192회(구·군·월마다 1회) + 1,000행을 넘는 단위의 추가 페이지.
- 반영: 192개 (구·군, 월) 단위를 모두 받아 검증한 뒤 **한 트랜잭션**으로 반영한다. 하나라도 실패하면(인증·한도·게이트웨이 오류, 페이지 행 수 불일치, 전체 건수 변화, 같은 페이지 반복, 잘못된 XML·DTD, 형식 오류 5% 초과, 기존 20건 이상 단위가 절반 미만으로 감소) 거래·통계·수집 상태를 바꾸지 않는다. 내용이 같은 단위는 다시 쓰지 않는다.
- 원천이 `000`으로 0건을 주면 '거래 없음'(row_count 0, result_code 000)으로, `03`(No Data)이면 result_code 03으로 따로 기록한다. 둘을 같은 것으로 확정하지 않았으므로 거래가 저장돼 있던 달이 03을 받으면 지우지 않고 `SOURCE_NO_DATA_CONFLICT`로 중단한다. 미수집·실패는 행이 없다. 오류 코드 01·02·04·05·23은 2회까지 재시도, 10·11·12·20·22·29·30·31·32는 즉시 실패.
- 정제: 금액은 원천 단위 만원(쉼표만 제거), 월세 0 = 전세, 1 이상 = 월세. 법정동 이름은 원문 그대로이며 행정동으로 바꾸지 않는다(`admin_dong_code`는 공식 매핑 단계 전까지 NULL). 동·호가 없어 같은 조건의 계약도 모두 보존한다.
- 통계(`apt_rent_stats`): 구·군/법정동 × 전세/월세 × 전체/신규 계약 × 전용면적(전체, 60㎡ 이하, 60~85㎡, 85㎡ 초과)별 건수, 보증금·월세의 **산술 평균**(FR-009, 계약의 `avgDeposit`·`avgMonthly`)과 25%·중앙값·75%(PostgreSQL `percentile_cont`). 전세·월세는 섞지 않으며 전세에는 월세 값이 없다. 5건 미만은 평균·중앙값을 내지 않고(`insufficient`), 20건 미만은 `low`. 면적이 없는 거래는 '전체'에만 들어간다. 예산 충족 비율은 `RentRepository.budget_fit`(월세는 보증금·월세 동시 충족). 아파트만이라 다른 주택 유형의 시세를 대표하지 않는다.

## DATA-02 대체 경로: 실거래가 공개시스템 CSV(내부 개발·검증용)
DATA-02 원래 요구사항(국토교통부 XML Open API·월별 자동 수집, 위 절)을 대신하지 않는다. API 문의 답변 전 행정동 단위 통계를 검증하기 위한 별도 경로다.
```bash
.venv/bin/python -m app.db.migrate
.venv/bin/python -m app.cli collect rent-csv --file "../data/raw/rent/아파트(전월세)_실거래가_<내려받은시각>.csv" \
    --codes <행정안전부 jscodeYYYYMMDD.zip> --addresses "../data/raw/addresses/<YYYYMM>_도로명주소 한글_전체분.zip" --dry-run
```
- CSV: CP949, 안내문·검색조건(계약일자 범위·아파트(전월세)·부산광역시) 뒤 21열. 원천 행 번호 NO가 1부터 끊김 없어야 완전한 파일로 본다(중간 누락·잘린 행·부산 밖·형식 오류는 전체 거부).
- 모든 열이 같은 행도 서로 다른 계약일 수 있어 삭제하지 않고 행 번호로 모두 보존한다. 같은 파일(SHA-256) 재수집은 변경 없음. 새 파일은 새 스냅숏으로 활성화하고 이전 스냅숏은 지우지 않는다. 통계는 활성 스냅숏 하나로만 만든다.
- API 표(`apt_rent_*`)와 CSV 표(`apt_rent_csv_*`)는 합산하지 않는다(같은 거래 이중 집계 방지).
- '월세' 표시인데 월세 0원 같은 구분 충돌 행은 보존하되 통계에서 뺀다.
- 행정동 연결: 법정동이 행정동 하나에만 속하면 그 관계(주소 DB에서 같은 지번이 다른 행정동이면 미확정), 여러 행정동이면 도로명주소 한글 전체분의 지번·관련지번 → 건물 행정동 코드가 정확히 하나이고 공식 관할 관계에 있을 때만. 행정동·법정동·관계 생성일이 계약일보다 늦으면 미확정. 한 거래는 많아야 한 행정동이며 미확정 거래는 사유와 함께 남긴다.
- 통계(`apt_rent_csv_stats`): 구·군·법정동·행정동(연결된 거래만) × 전세/월세 × 전체/신규 × 면적 구간, 산술평균·중앙값·사분위, 표본 5건 미만이면 값 숨김. 행정동 통계의 `possible_unlinked`는 그 행정동에 속할 수도 있지만 확정하지 못한 거래 수이며, 0보다 크면 일부 거래만 반영한 통계다.
- 이용 조건: 공공데이터포털은 이용허락범위 제한 없음으로 표시하지만, 실거래가 공개시스템은 '법적 효력 없는 참고용, 외부 공개 시 신고일 기준 공식통계 사용'을 안내한다. 사용자 서비스 공개는 제공처 확인·팀 합의 전 보류.

## 학교 기본정보 수집 (DATA-05 NEIS)
1. [나이스 교육정보 개방 포털](https://open.neis.go.kr/portal/guide/actKeyPage.do)에 로그인해 인증키를 신청한다(신청 즉시 발급, 마이페이지에서 확인).
2. `backend/.env`에 `NEIS_API_KEY=인증키`를 넣는다. 커밋·공유하지 않는다(이용약관상 키 공개 금지).
3. 학기마다 한 번 실행한다. 여러 번 실행해도 안전하다.
```bash
.venv/bin/python -m app.db.migrate
.venv/bin/python -m app.cli collect schools --dry-run   # 저장하지 않고 건수·학교급만 확인
.venv/bin/python -m app.cli collect schools             # 실제 적재(종료 코드: 성공 0, 실패 1, 설정 없음 2)
```
- 공식 확인(2026-11-28): `GET https://open.neis.go.kr/hub/schoolInfo`(KEY, Type=json, pIndex, pSize=100, ATPT_OFCDC_SC_CODE=C10 부산광역시교육청). 이용 허락 범위 제한없음, 저작자 및 출처 표시 조건. 오류 코드표·pSize 최대값·호출 한도는 공식 페이지에 없어 미확인이며, 정상 코드 `INFO-000`이 아니면 모두 실패로 처리한다.
- 실제 확인(2026-11-28): 부산 672건(7쪽). 서버는 `Accept: application/json` 머리글이 있으면 HTTP 500을 돌려주므로 클라이언트는 Accept를 보내지 않는다.
- 원천 값만 저장한다(학교명·학교종류·설립·남녀공학·도로명주소·우편번호·전화·홈페이지·관할 교육지원청·원천 수정일). NEIS는 좌표를 주지 않으므로 `lat`·`lng`는 비워 두며 수집기는 좌표를 쓰지 않는다.
- 학교 코드가 빈 행(개교 전 가칭 학교)은 임의 ID를 만들지 않고 적재하지 않으며, 이름·학교종류·설립일을 CLI 출력과 건수로 남긴다(원본 응답 파일도 보관). 도로명주소가 없는 학교(실제 7곳, 한국과학영재학교 등)는 주소·구·군을 비운 채 저장하고 `address_status=missing`으로 표시한다(좌표 연결 안 함). 구·군은 도로명주소의 구·군 이름(`부산광역시`·`부산` 다음)이 정확히 맞을 때만 정한다. 설립일(FOND_YMD)이 미래면 개교 예정 학교다.
- 모든 페이지가 완전할 때만 한 트랜잭션으로 반영한다. 페이지 간 전체 건수 변화·행 수 불일치·학교 코드 중복·항목 누락·자료형 이상이면 반영하지 않는다.
- 부산광역시교육청(C10) 학교에 다른 시·도로 시작하는 주소가 오면(`서울특별시`·`경남` 등) `SOURCE_REGION_MISMATCH`로 전체를 거부한다. `부산 …` 줄임 표기와 시·도 표기가 없는 주소는 거부하지 않는다.
- 설립일이 조회일(KST)보다 미래면 개교 예정(`opening_status=planned`)으로 보고 운영 학교 반경 조회(`SchoolRepository.near`)에서 뺀다. 설립일로 폐교를 추정하지 않는다.
- 학교 수집과 좌표 연결은 같은 advisory lock을 써서 동시에 실행되지 않는다.
- 삭제·제공 종료 표시를 하지 않는다(DATA-03·04와 같은 정책). 저장된 학교가 새 응답에 하나라도 없으면 `SOURCE_MISSING_EXISTING`으로 전체를 거부하고 기존 데이터·최근 수집일을 유지한다. 폐교·운영 종료는 공식 근거를 확인한 별도 절차로만 반영한다(미구현, 후속 관리자 기능).

## 학교 좌표 연결 (DATA-05-LOC 전국초중등학교위치표준데이터)
1. [공공데이터포털 15021148](https://www.data.go.kr/data/15021148/standard.do)에서 CSV를 내려받아 `data/raw/schools/`에 둔다(제공 한국교육시설안전원, 소관 교육부, 수시 갱신).
2. 학교 기본정보를 먼저 수집한 뒤 연결한다. 여러 번 실행해도 안전하다.
```bash
.venv/bin/python -m app.cli collect school-locations --file ../data/raw/schools/<파일>.csv --dry-run   # 연결 결과만 확인
.venv/bin/python -m app.cli collect school-locations --file ../data/raw/schools/<파일>.csv
```
- 두 원천의 식별자 체계가 다르다(위치 자료 학교ID `B000012153`·교육청 `7150000`, NEIS 학교코드 7자리·`C10`). 그래서 학교명·학교급·구·군·도로명주소(도로명+건물번호)·설립형태가 모두 맞고 후보가 하나일 때만 연결한다. 이름만 같거나 후보가 여럿이면 미연결로 두고 사유(`address_mismatch`·`district_mismatch`·`ambiguous_candidates`·`location_conflict`·`not_opened_yet`·`level_not_in_location_data` 등)를 남긴다.
- 운영상태가 `운영`이 아니거나 좌표가 숫자가 아니거나 부산 범위(위도 34.85~35.45, 경도 128.70~129.40) 밖이면 그 행을 쓰지 않는다. 좌표를 만들지 않는다.
- 반영 트랜잭션 안에서 학교 행을 잠그고 매칭에 쓴 주소가 지금도 같은지 다시 확인한다(다르면 `SOURCE_CHANGED`로 전체 롤백).
- 이미 검증된 좌표에서 새 파일의 좌표가 500m(`MAX_COORD_SHIFT_M`, 공식 기준이 아닌 임시 검토 기준: 학교 부지 크기를 넘는 거리)보다 멀리 바뀌면 주소 변경 여부와 관계없이 자동 반영하지 않고 기존 좌표·출처를 둔 채 `location_review=COORDINATE_JUMP`와 새 값을 기록한다(실제 이전도 공식 근거 확인 전까지 보류). 검토 표시는 재수집·주소 표기 변경으로 풀리지 않으며, 새 파일 좌표가 기준 안으로 돌아올 때만 해제된다. 주소 표기만 바뀐 경우(괄호 부기·띄어쓰기, 정규화 키 같음)는 검증된 좌표를 계속 쓰고, 실질적으로 바뀐 주소에는 이전 좌표를 노출하지 않는다(`location_stale`).
- 좌표 출처 기준일(`data_sources.base_date`)은 실제 저장된 좌표의 최신 위치 자료 기준일이다(검토 보류 후보 제외). 입력 파일 기준일은 작업 이력(`collection_jobs.base_date`)에 따로 남는다.
- 학교정보 기준일(`base_date`)과 좌표 기준일(`location_base_date`, 데이터기준일자)을 따로 저장한다. 이미 연결된 학교가 새 파일에서 연결되지 않으면 전체를 거부한다(누락만으로 좌표를 지우지 않음). 연결 뒤 NEIS 주소가 바뀌면 좌표는 남기되 조회에서 쓰지 않는다(`location_stale`, 재확인 필요).

## 부산 행정동·관할 법정동·대표 좌표 (ADM-01·ADM-02, 동네 추천 단위)
```bash
.venv/bin/python -m app.cli collect admin-dongs --file ../data/raw/admin_dongs/jscode20261111.zip \
    --sgis "../data/raw/admin_dongs/국가데이터처_SGIS 행정구역 통계 및 경계_20250630.zip" --dry-run   # 저장 없이 확인
```
- 행정안전부 「행정기관(행정동) 및 관할구역(법정동) 코드」(KIKcd_H·KIKcd_B·KIKmix, CP949 고정폭)에서 말소되지 않은 부산 행정동과 관할 법정동을 읽는다. 행정동 코드와 법정동 코드는 다른 체계이며 섞지 않는다. 법정동이 여러 행정동에 걸칠 수 있다(N:M).
- 대표 좌표는 SGIS 행정동 경계(UTM-K)에서 같은 시군구·같은 이름(행정안전부 '영주제1동' ↔ SGIS '영주1동' 표기 차이만 허용)이 1:1일 때만 연결하고, 경계 안에 있는 점(가장 넓은 조각의 면적 중심 또는 내부 가로선 구간의 가운데)을 WGS84로 바꿔 저장한다. 연결되지 않으면 좌표를 비워 둔다(구·군청 좌표 대체 금지). 코드 기준일과 경계 기준일을 따로 저장한다.
- 행을 지우지 않는다. 저장된 행정동이 새 원천에 없으면 전체 거부, 원천에서 빠진 관할 관계는 `ended_at`만 남긴다.
- 전월세는 한 행정동에만 속한 법정동의 거래만 그 행정동에 넣는다(여러 행정동에 걸친 법정동은 중복 집계하지 않도록 제외).

## 지도·주변 시설 (DATA-06 카카오)
- 서버 `app/map_service.py`(COMP-10)가 카카오 로컬 REST API로 주소 → 좌표 변환과 카테고리 장소 검색을 한다. `KAKAO_LOCAL_ENABLED=true`와 REST API 키가 있을 때만 호출하며, 꺼져 있거나 실패해도 다른 API는 그대로 동작한다.
- 카카오 무료 쿼터는 개발자 계정의 **첫 번째로 활성화한 앱에만** 있고(2026-07-21 변경), 초과분은 비즈월렛 연결 시 유료다(카테고리 검색 2원/건). 이 서버는 하루 요청 상한(`KAKAO_DAILY_CALL_LIMIT`)에 닿으면 보내지 않는다.
- 결과는 서버 메모리에만 최대 24시간 캐시하고 DB·파일·로그에 저장하지 않는다(운영정책 제5조 제20·30호). 메타(total_count·pageable_count·is_end의 자료형과 pageable ≤ total·쪽당 30건 이하)와 모든 문서(좌표 문자열의 유한성·대한민국 범위, 장소 ID·이름, 주소 이름)를 확인한 정상 응답만 캐시한다. 잘못된 문서가 하나라도 있으면 응답 전체를 오류로 본다. 끝(is_end)이 아닌데 빈 쪽이면 불완전으로 표시한다. 거리는 모두 직선거리(Haversine)이며 반경 판정은 반올림 전 값으로 한다(표시만 반올림). 시설 수는 카카오 검색 결과 기준이다(최대 45쪽 × 15건, 실제 예: 부산시청 500m 카페 total 89·pageable 45).
- `complete=True`는 마지막 쪽까지 받았고, 고유 장소 ID 수·쪽 간 메타·노출 한도가 맞고, 중복·형식 불량·분류 불일치가 없을 때만이다. 영향은 `quality`(중복·형식 불량·다른 분류·반경 밖·결과 제한·메타 변화·노출 한도)로 따로 센다.
- 공원·도서관·체육시설은 카테고리 코드가 없어 키워드 검색(`/v2/local/search/keyword.json`)과 분류명 필터를 쓴다(공원 `여행 > 공원`, 도서관 `… > 도서관`, 체육시설 `스포츠,레저 > 스포츠시설`, 2026-11-28 실제 응답 확인). 키워드 결과는 항상 `complete=False`(실제 시설 전체 수가 아님).
- 운영 제한: 일일 상한·캐시는 프로세스 메모리 기준이라 재시작하면 초기화되고 워커가 여럿이면 따로 센다. 카카오 콘솔의 실제 사용량과 다를 수 있으므로 운영 전 공유 저장소(예: DB의 날짜별 카운터) 기반 상한이나 콘솔 사용량 알림이 필요하다(미구현). 키워드 검색은 시설 종류마다 호출이 늘어나므로(쪽당 1회) 추천 계산에 쓸 때는 반경·결과 상한을 작게 둔다.
- 프론트 지도는 카카오맵 JavaScript SDK(`frontend/src/lib/kakao-map-sdk.ts`, JavaScript 키 + 등록 도메인)로 그린다. 화면 연결은 후속 단계다.

## 데이터 출처·이용 조건 (NFR-010)
| ID | 데이터 | 제공 기관 | 이용 조건(2026-11-25 공식 페이지) | 상태 |
|---|---|---|---|---|
| DATA-01 | [대한민국 공공서비스(혜택) 정보](https://www.data.go.kr/data/15113968/openapi.do) | 행정안전부 | 이용허락범위 제한 없음 | 실제 320건(개발·시연 DB) |
| DATA-02 | [아파트 전월세 실거래가 자료](https://www.data.go.kr/data/15126474/openapi.do) | 국토교통부 | 이용허락범위 제한 없음(2026-11-28 재확인) | 수집기 구현, Open API 오류 04 문의 중. 대체: 실거래가 공개시스템 CSV 56,737건(내부 검증 환경 전용, 공개 이용 조건 확인 필요) |
| DATA-03 | [도시철도 역정보](https://www.data.go.kr/data/3077187/fileData.do) | 부산교통공사 | 이용허락범위 제한 없음 | 실제 140곳(시연 DB) |
| DATA-04 | [전국생활쓰레기배출정보표준데이터](https://www.data.go.kr/data/15025450/standard.do) | 행정안전부(지자체 등록) | 이용허락범위 제한 없음 | 실제 배출 규칙 128건(시연 DB) |
| DATA-05 | [학교기본정보](https://open.neis.go.kr/portal/data/service/selectServicePage.do?infId=OPEN17020190531110010104913&infSeq=2) | 부산광역시교육청(NEIS) | 이용 허락 범위 제한없음, 저작자·출처 표시(2026-11-28 재확인) | 실제 664곳(시연 DB, 테스트 DB `real_data05` 657곳), 개발 DB 미적재 |
| ADM-01 | 행정기관(행정동) 및 관할구역(법정동) 코드(jscode20261111) | 행정안전부 | 이용 조건 확인 필요 | 수집기 구현, 실제 원천 확인(테스트 임시 스키마) |
| ADM-02 | SGIS 행정구역 경계(행정동, 2025년 2분기) | 국가데이터처 | 이용 조건 확인 필요 | 대표 좌표 산출, 실제 원천 확인(테스트 임시 스키마) |
| DATA-05-LOC | [전국초중등학교위치표준데이터](https://www.data.go.kr/data/15021148/standard.do) | 한국교육시설안전원(소관 교육부) | 페이지에 이용허락범위 표기 없음(무료, 포털 정책 확인 필요) | 실제 연결 603곳(시연 DB·테스트 DB, 0015 기준점) |
| DATA-06 | 카카오맵·로컬 API | 카카오 | 사용자 환경 개선 목적 캐시만·최신 유지, 사전 승낙 없는 DB화 금지(운영정책 제5조, 2026-11-28 확인) | 서버 연동 기반 구현, 실제 REST 5회·지도 SDK 표시 확인(2026-11-28, 기본 비활성) |
| DATA-07 | 정착 안내 문서(중구·서구·동래구 30건) | 부산 중구·서구·동래구 | 페이지에 표시된 공공누리 제1·2유형만(제2유형은 상업적 이용금지). 표시 없음·제3·4유형·자동 접근 제한 페이지 제외 | 수집(개발 DB). **사람 이용 확인 0건 → 30건 모두 검색·외부 AI 전송 제외**(docs/RAG_LICENSE_REVIEW.md) |
| SUPP-01 | [찾기 쉬운 생활법령정보](https://www.easylaw.go.kr/)(정착 절차 8건) | 법제처 | 영리 포함 자유 이용, 출처 표시. DATA-07과 구분되는 보충 자료(요구사항 변경 제안) | 수집·색인(2026-11-26) |

## AI 정착 상담 (GroqCloud 무료 + 로컬 임베딩)
```bash
.venv/bin/python -m app.db.migrate
.venv/bin/python -m app.cli models download     # 임베딩 모델 약 135MB(고정 revision·SHA-256 확인), 한 번만
.venv/bin/python -m app.cli collect documents   # 안내 문서 수집(robots.txt·이용 조건을 매번 확인)
.venv/bin/python scripts/rag_candidate.py check  # 승인 문서만으로 후보 색인을 임시로 만들어 점검(외부 호출 없음)
.venv/bin/python -m app.cli index documents --confirm-switch  # B 승인 후에만: 이용 가능 문서만 새 컬렉션에 색인하고 전환
```
- **흐름**: 질문·최근 대화 마스킹 → 의도 분류(LLM) → 정착 상담은 로컬 임베딩·검색 → 근거 기반 생성(LLM, 엄격한 JSON 스키마) → 근거 번호·숫자·금액·기한·주소 확인 → 출력 마스킹. 확인되지 않으면 답변 대신 "근거 없음"이다.
- **임베딩**: `intfloat/multilingual-e5-small`(MIT, revision 고정, ONNX int8, 384차원, 평균 풀링·L2 정규화, `query:`/`passage:`). CPU에서 실행하고 질문·문서를 외부 추론 API로 보내지 않는다. 첫 상담 때 한 번 올린다(메모리 약 0.4GB).
- **색인**: 조각 목표 350토큰·중첩 50토큰(실제 토크나이저, 상한 480<512), cosine. 컬렉션 이력은 `vector_indexes`에 있고 `active`만 검색한다. 이전·실패 컬렉션은 지우지 않는다.
- **무료 한도**: 공식 문서 기준 분당 30회·하루 1,000회·분당 8,000토큰·하루 200,000토큰(계정에서 다를 수 있음). 상담 1건은 약 2,000토큰·2회 호출. 429는 `retry-after`를 따르고 그동안 외부로 보내지 않는다. 키 순환·다중 계정을 쓰지 않는다.
- **실패**: 호출당 15초, 1회 재시도, 전체 30초. 시간 초과는 504 `TIMEOUT`, 그 밖은 503 `AI_UNAVAILABLE`. 혜택·출처 등 비AI 기능은 계속 동작한다.
- **개인정보**: 질문·답변·대화를 저장하거나 로그에 남기지 않는다. 최근 대화는 요청에 실린 값만 쓰고 버린다. Groq의 Zero Data Retention은 콘솔 설정이라 코드로 확인할 수 없으므로 **합성 입력만 사용**하고 공개 배포하지 않는다.
- **혜택 질문**: 정형 조회(구·군·연령대·가구) 후보 중 질문 주제와 맞는 혜택만 별도 혜택 색인(`movehome_benefits_*`)에서 찾고, 답은 LLM 없이 DB 원문 값으로 만든다(금액·자격 생성 없음, 기간 지남·기간 내·확인 필요 구분).
- **동네·학교 질문**: 동네 추천·비교·학교 조회 기능과 같은 계산으로 답한다(행정동 이름이 있으면 그 동네 정보, 없으면 저장한 생활 조건으로 추천 3곳). '거기·그 동네'는 같은 대화의 마지막 행정동으로 바꾼다.
- **모델**: 텍스트 `openai/gpt-oss-20b`, 사진 `qwen/qwen3.8-27b`(Groq Preview) 후보. 설정(`AI_TEXT_MODEL`·`AI_INTENT_MODEL`·`AI_VISION_MODEL`)만 바꾸면 된다(NFR-005).
- **평가**: `eval/`에 최종 평가 문항이 있다. `python eval/run_eval.py retrieval|masking`은 무료, `intent --live`·`rag --live`는 Groq를 호출한다.

프론트 혼합 모드: `VITE_MOCK_DISABLE=session,chat,benefits,dataSources VITE_API_BASE_URL=http://localhost:8000 npm run dev`

## Vector Store 색인 규칙
실제 색인 전에 컬렉션의 거리 방식(cosine)·임베딩 모델·차원을 확인하고 다르면 `VectorStoreIncompatible`로 거부한다. 기존 컬렉션은 지우지 않으며 모델을 바꿀 때는 `CHROMA_COLLECTION`에 새 버전 이름을 쓴다. 상담 검색은 이미 있는 활성 컬렉션만 열고 새로 만들지 않는다.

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
FastAPI(MIT), Starlette(BSD-3-Clause), Uvicorn(BSD-3-Clause), Pydantic·pydantic-settings(MIT), psycopg·psycopg-pool(LGPL-3.0), ChromaDB(Apache-2.0), PostgreSQL(PostgreSQL License), pytest(MIT), HTTPX(BSD-3-Clause), ONNX Runtime(MIT), Tokenizers(Apache-2.0), NumPy(BSD-3-Clause). 임베딩 모델 multilingual-e5-small(MIT). 로컬 OCR: RapidOCR(Apache-2.0), 한국어 인식 모델 PP-OCRv5 korean(PaddleOCR, Apache-2.0), Pillow(MIT-CMU), OpenCV headless(Apache-2.0), Shapely(BSD-3-Clause), pyclipper(MIT), OmegaConf(BSD), colorlog(MIT), PyYAML(MIT), six(MIT). LLM·VLM은 GroqCloud의 모델(gpt-oss·Qwen)을 API로 호출한다(모델 파일 미포함). pgserver는 로컬 개발 전용(배포·CI 미사용)이며 패키지 메타데이터에 라이선스 표기가 없어 팀 확인이 필요하다.
