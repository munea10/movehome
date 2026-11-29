-- MoveHome DB 최소 권한 역할 예시(신규 환경용 템플릿). 실행하지 않은 예시이며 비밀번호는 넣지 않는다.
-- 기존 DB(movehome·movehome_test·movehome_demo)에 적용하려면 docs/DB_SECURITY.md의 전환 절차와 B 승인이 필요하다.
-- 비밀번호는 psql의 \password 명령으로 따로 정한다(이 파일·명령 기록·채팅에 남기지 않는다).
-- 실행 예(슈퍼유저, 신규 환경): psql -v ON_ERROR_STOP=1 -v db=movehome -f db-roles.example.sql

-- 1) 역할: 마이그레이션 소유자(스키마 변경), 앱 실행(데이터 읽기·쓰기만), 읽기 전용(점검·평가)
CREATE ROLE movehome_owner LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE movehome_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE movehome_readonly LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;

-- 2) DB 접속: PUBLIC 접속을 막고 필요한 역할만 허용한다
REVOKE CONNECT, TEMPORARY ON DATABASE :"db" FROM PUBLIC;
GRANT CONNECT ON DATABASE :"db" TO movehome_owner, movehome_app, movehome_readonly;
ALTER DATABASE :"db" OWNER TO movehome_owner;

-- 3) 스키마: 객체 생성은 소유자만
\connect :"db"
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
ALTER SCHEMA public OWNER TO movehome_owner;
GRANT USAGE ON SCHEMA public TO movehome_app, movehome_readonly;

-- 4) 표 권한: 소유자가 만든 표에 자동으로 적용(마이그레이션은 movehome_owner로 실행)
ALTER DEFAULT PRIVILEGES FOR ROLE movehome_owner IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO movehome_app;
ALTER DEFAULT PRIVILEGES FOR ROLE movehome_owner IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO movehome_app;
ALTER DEFAULT PRIVILEGES FOR ROLE movehome_owner IN SCHEMA public
    GRANT SELECT ON TABLES TO movehome_readonly;

-- 5) 이미 있는 표(전환 시): 소유권을 movehome_owner로 옮긴 뒤 권한을 준다(docs/DB_SECURITY.md 2단계)
-- GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO movehome_app;
-- GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO movehome_app;
-- GRANT SELECT ON ALL TABLES IN SCHEMA public TO movehome_readonly;
