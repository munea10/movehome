# DB 보안·실행 환경 정리(초안, 2026-11-29)

작성: Claude Code(팀원 B 작업). 실제 DB 권한·비밀번호·인증 설정은 바꾸지 않았다. 아래 전환은 **B 승인 후** 실행한다.

## 1. 현재 상태(읽기 전용 점검 `scripts/db_audit.py`, 2026-11-29)

| 항목 | 개발 DB `movehome` | 테스트 DB `movehome_test` | 시연 DB `movehome_demo` |
|---|---|---|---|
| 앱 계정 | `movehome`(슈퍼유저) | `movehome`(같은 슈퍼유저) | `movehome_demo`(전용, 슈퍼유저 아님) |
| PUBLIC 접속(CONNECT) | 허용 | 허용 | 막음 |
| 마이그레이션 | 0004(개발용 옛 구조) | 테스트마다 임시 스키마에 최신 적용 | 0016 |

- PostgreSQL 컨테이너 pg_hba: 규칙 7개 중 trust 6개(컨테이너 안 로컬·루프백, 공식 이미지 기본값). 호스트(Windows)에서의 접속은 scram-sha-256.
- 결과적으로 시연 계정도 개발·테스트 DB에 **접속은 가능**하다(PUBLIC CONNECT). 시연 계정은 그 DB의 표 권한이 없어 읽기·쓰기는 막힌다.

## 2. 목표 구조

| 역할 | 용도 | 권한 |
|---|---|---|
| `movehome_owner` | 마이그레이션 실행 | DB·스키마 소유, 표 생성 |
| `movehome_app` | API 서버 실행 | 표 읽기·쓰기만(DDL·역할·DB 생성 없음) |
| `movehome_readonly` | 점검·평가 도구 | 읽기만 |
| `movehome_demo` | 시연 DB 전용(현재 유지) | 시연 DB 소유, 다른 DB 접속 불가(PUBLIC CONNECT 회수 후) |

- 개발·테스트·시연 DB마다 역할을 따로 둔다(예: `movehome_test_app`). 테스트 도구는 임시 스키마를 만들 권한만 있는 테스트 전용 역할을 쓴다.
- 신규 환경 예시 SQL: `backend/docker/db-roles.example.sql`(비밀번호는 `\password`로 따로, 파일·기록에 남기지 않음).
- pg_hba: 신규 환경은 `local`·`host` 모두 `scram-sha-256`. Docker는 `POSTGRES_HOST_AUTH_METHOD=scram-sha-256`과 `POSTGRES_INITDB_ARGS=--auth-local=scram-sha-256 --auth-host=scram-sha-256`로 처음 만들 때만 적용된다(기존 볼륨에는 적용되지 않음).

## 3. 기존 DB를 보존하는 전환 절차(B 승인 후, 한 단계씩)

1. 백업: `docker exec movehome-postgres-1 pg_dump -U movehome -Fc movehome > backup_movehome.dump`(각 DB). 복원 시험을 먼저 한다.
2. 역할 생성: `db-roles.example.sql`의 1)만 실행하고 `\password movehome_app` 등으로 비밀번호를 정한다.
3. 권한 부여: 각 DB에서 4)·5)의 GRANT를 실행한다(소유권 이전은 마지막에).
4. 앱 확인: `backend/.env`의 `DATABASE_URL`만 새 앱 계정으로 바꿔 `python scripts/db_audit.py`와 상태 확인(`/api/health`의 `schema: ok`)을 한다. 문제가 있으면 원래 URL로 되돌린다(데이터 변경 없음).
5. PUBLIC 접속 회수: `REVOKE CONNECT ON DATABASE movehome FROM PUBLIC;`(테스트 DB도 같음) 후 GRANT로 필요한 역할만 허용. 시연 계정이 개발·테스트 DB에 접속하지 못하는지 확인.
6. 슈퍼유저 비밀번호 교체·trust 규칙 정리는 컨테이너 재생성 계획과 함께 한다(기존 볼륨 보존, `docker compose down -v` 금지).

## 4. 실행 환경 가드(구현됨)

- 시연: `scripts/demo.py serve` — `.env.demo`만 읽음, DB·계정 `movehome_demo` 고정, 127.0.0.1·단일 워커, 외부 API·관리자·예약 꺼짐.
- AI 검증: `scripts/ai_verify.py check|serve|eval` — `.env.ai-verify`만 읽음, 시연 DB만, ChromaDB 서버 금지(로컬 폴더), 제공자별 승인 표시·ZDR·낮은 상한.
- 앱 시작 시 마이그레이션 상태를 기록하고, `/api/health`에 `schema`(ok·outdated·missing·mismatch)를 보인다. 표·열이 없는 DB에서는 503 `SCHEMA_OUTDATED`로 안내한다(표 이름 등 원문 비노출).
- 새 마이그레이션은 0016부터. 0001~0015는 바꾸지 않는다. 0016(관리자 색인 작업 종류 허용)은 임시 스키마 시험 후 시연 DB에만 적용(데이터 해시·좌표 603·기준점 603 동일 확인).
