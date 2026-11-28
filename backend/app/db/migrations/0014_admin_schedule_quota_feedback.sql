-- 관리자 인증·예약 수집·외부 호출 상한·피드백 분류(NFR-007, FR-018·019, UC-008, NFR-009)
-- 번호: 다른 Worktree가 0013까지 사용. 표 추가·열 추가만 한다(기존 행·열은 지우거나 바꾸지 않는다).

-- 관리자 인증 세션. 익명 사용자 세션(메모리 SessionStore)과 분리한다.
-- 토큰·CSRF 값은 SHA-256 해시만 저장한다(원문은 저장·로그하지 않음). 여러 워커·재시작에서도 같은 판정을 한다.
CREATE TABLE admin_sessions (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    token_hash   char(64) NOT NULL UNIQUE CHECK (token_hash ~ '^[0-9a-f]{64}$'),
    csrf_hash    char(64) NOT NULL CHECK (csrf_hash ~ '^[0-9a-f]{64}$'),
    account_id   bigint NOT NULL REFERENCES admin_accounts (id) ON DELETE CASCADE,
    created_at   timestamptz NOT NULL DEFAULT now(),
    last_seen_at timestamptz NOT NULL DEFAULT now(),
    expires_at   timestamptz NOT NULL,
    revoked_at   timestamptz,
    CHECK (expires_at > created_at)
);
CREATE INDEX admin_sessions_account_idx ON admin_sessions (account_id) WHERE revoked_at IS NULL;

-- 로그인 실패 전체 집계(분 단위). 없는 아이디를 이용한 대입도 막는다. 아이디·IP는 저장하지 않는다.
CREATE TABLE admin_login_failures (
    bucket   timestamptz PRIMARY KEY,
    failures integer NOT NULL CHECK (failures > 0)
);

-- 예약 수집 회차. (데이터 종류, 회차) 한 번만 실행한다(서버 재시작·여러 워커 중복 방지).
CREATE TABLE collection_schedule_runs (
    dataset      text NOT NULL CHECK (dataset IN ('benefits', 'rent', 'stations', 'waste', 'schools', 'documents')),
    slot         text NOT NULL CHECK (slot ~ '^[0-9A-Za-z-]{1,40}$'),
    due_at       timestamptz NOT NULL,
    claimed_at   timestamptz NOT NULL DEFAULT now(),
    outcome      text NOT NULL CHECK (outcome IN ('started', 'skipped')),
    job_id       uuid REFERENCES collection_jobs (id) ON DELETE SET NULL,
    skip_code    text CHECK (skip_code ~ '^[A-Z0-9_]{1,40}$'),
    PRIMARY KEY (dataset, slot),
    CHECK ((outcome = 'started') = (skip_code IS NULL))
);
COMMENT ON TABLE collection_schedule_runs IS '예약 회차별 실행 여부. 결과(성공·실패)는 job_id의 collection_jobs에서 본다.';

-- 외부 API 일일 호출 수(제공자·한국 날짜별). 개인정보·인증키·요청 본문·주소는 저장하지 않는다.
-- synthetic=true는 시험용 합성 호출(실제 사용량과 섞지 않는다).
CREATE TABLE external_call_usage (
    provider   text NOT NULL CHECK (provider ~ '^[a-z0-9_]{1,40}$'),
    usage_day  date NOT NULL,
    synthetic  boolean NOT NULL DEFAULT false,
    used       integer NOT NULL CHECK (used >= 0),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (provider, usage_day, synthetic)
);
COMMENT ON TABLE external_call_usage IS '서버가 보낸 외부 호출 시도 수(재시도 포함). 제공자 콘솔의 실제 사용량을 대신하지 않는다.';

-- 피드백 집계용 답변 종류. 질문·답변·세션과 연결하지 않는다(이전 행은 NULL).
ALTER TABLE answer_feedback ADD COLUMN answer_kind text
    CHECK (answer_kind IN ('settlement', 'neighborhood', 'benefit', 'school', 'other', 'image'));
