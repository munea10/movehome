-- MoveHome 초기 스키마 (SDD COMP-13 RDB Repository, SRS 7장 DATA-01~07)
-- 원칙
-- - 세션성 개인정보(생활 조건, 대화 원문, 사용자 이미지)는 영구 테이블에 저장하지 않는다. 서버 세션 메모리에만 둔다.
-- - 확인되지 않은 값은 NULL로 두고 임의로 채우지 않는다. 출처(source_id)와 기준일(base_date)을 함께 기록한다.
-- - 카카오(DATA-06) 장소 결과는 이용약관의 저장·캐시 허용 범위 확인 전까지 테이블을 두지 않는다.
-- - 코드값(구·군 외 가구·연령·시설·데이터 종류 등)은 API 계약 미확정 상태의 임시 값이다.

-- 데이터 출처·이용 조건 (FR-017, NFR-010)
CREATE TABLE data_sources (
    id           text PRIMARY KEY CHECK (id ~ '^[A-Z0-9-]{1,20}$'),
    name         text NOT NULL CHECK (btrim(name) <> ''),
    agency       text NOT NULL CHECK (btrim(agency) <> ''),
    usage_terms  text NOT NULL CHECK (btrim(usage_terms) <> ''),
    update_cycle text,
    url          text CHECK (url ~ '^https?://'),
    base_date    date,
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE data_sources IS '공공데이터·문서 출처와 이용 조건. base_date는 실제 수집한 정보 기준일(수집 전 NULL).';

-- 부산 16개 구·군 (참조 데이터)
CREATE TABLE districts (
    code char(5) PRIMARY KEY CHECK (code ~ '^26[0-9]{3}$'),
    name text NOT NULL UNIQUE
);
COMMENT ON TABLE districts IS '부산 구·군. code는 법정동코드 앞 5자리(국토교통부 실거래가 LAWD_CD와 같은 체계).';

-- 행정동 (FR-007 추천 단위)
CREATE TABLE admin_dongs (
    code          char(10) PRIMARY KEY CHECK (code ~ '^26[0-9]{8}$'),
    district_code char(5) NOT NULL REFERENCES districts (code),
    name          text NOT NULL CHECK (btrim(name) <> ''),
    lat           double precision CHECK (lat BETWEEN 33 AND 39),
    lng           double precision CHECK (lng BETWEEN 124 AND 132),
    source_id     text NOT NULL REFERENCES data_sources (id),
    collected_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (district_code, name),
    CHECK ((lat IS NULL) = (lng IS NULL))
);
CREATE INDEX admin_dongs_district_idx ON admin_dongs (district_code);

-- 공공서비스·지원 혜택 (DATA-01, FR-010·011)
CREATE TABLE benefits (
    id              text PRIMARY KEY CHECK (id ~ '^[A-Za-z0-9_-]{1,100}$'),
    title           text NOT NULL CHECK (btrim(title) <> ''),
    agency          text NOT NULL CHECK (btrim(agency) <> ''),
    level           text NOT NULL CHECK (level IN ('city', 'district')),
    district_code   char(5) REFERENCES districts (code),
    target          text NOT NULL,
    summary         text NOT NULL,
    content         text NOT NULL,
    apply_method    text NOT NULL,
    apply_period    text,
    contact         text,
    url             text NOT NULL CHECK (url ~ '^https?://'),
    -- 원문에서 확인한 대상 연령대·가구 형태 코드. 비어 있으면 제한 없음 또는 미확인(자격 판단은 소관 기관 확인 필요).
    age_groups      text[] NOT NULL DEFAULT '{}',
    household_types text[] NOT NULL DEFAULT '{}',
    base_date       date,
    source_id       text NOT NULL REFERENCES data_sources (id),
    collected_at    timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),
    CHECK ((level = 'city' AND district_code IS NULL) OR (level = 'district' AND district_code IS NOT NULL))
);
CREATE INDEX benefits_scope_idx ON benefits (level, district_code);

-- 아파트 전월세 실거래 (DATA-02). 원천 자료는 법정동 단위이며 행정동 연결은 후속 PoC 대상이다.
CREATE TABLE rent_transactions (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    district_code       char(5) NOT NULL REFERENCES districts (code),
    legal_dong_name     text NOT NULL,
    apartment_name      text NOT NULL,
    contract_date       date NOT NULL,
    deposit_manwon      integer NOT NULL CHECK (deposit_manwon >= 0),
    monthly_rent_manwon integer NOT NULL CHECK (monthly_rent_manwon >= 0),
    area_m2             numeric(7, 2) NOT NULL CHECK (area_m2 > 0),
    floor               integer,
    build_year          smallint CHECK (build_year BETWEEN 1900 AND 2100),
    source_id           text NOT NULL REFERENCES data_sources (id),
    collected_at        timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT rent_transactions_natural_key UNIQUE NULLS NOT DISTINCT
        (district_code, legal_dong_name, apartment_name, contract_date, deposit_manwon, monthly_rent_manwon, area_m2, floor)
);
CREATE INDEX rent_transactions_area_date_idx ON rent_transactions (district_code, legal_dong_name, contract_date DESC);

-- 동네 비교·추천용 월별 집계 (FR-007·009)
CREATE TABLE rent_stats (
    district_code           char(5) NOT NULL REFERENCES districts (code),
    legal_dong_name         text NOT NULL,
    period_month            date NOT NULL CHECK (period_month = date_trunc('month', period_month)::date),
    housing_type            text NOT NULL CHECK (housing_type IN ('monthly', 'jeonse')),
    avg_deposit_manwon      integer NOT NULL CHECK (avg_deposit_manwon >= 0),
    avg_monthly_rent_manwon integer CHECK (avg_monthly_rent_manwon >= 0),
    sample_count            integer NOT NULL CHECK (sample_count > 0),
    computed_at             timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (district_code, legal_dong_name, period_month, housing_type),
    CHECK ((housing_type = 'jeonse') = (avg_monthly_rent_manwon IS NULL))
);

-- 도시철도역 (DATA-03)
CREATE TABLE subway_stations (
    id            text PRIMARY KEY CHECK (id ~ '^[A-Za-z0-9_-]{1,40}$'),
    name          text NOT NULL CHECK (btrim(name) <> ''),
    line          text NOT NULL CHECK (btrim(line) <> ''),
    district_code char(5) REFERENCES districts (code),
    lat           double precision NOT NULL CHECK (lat BETWEEN 33 AND 39),
    lng           double precision NOT NULL CHECK (lng BETWEEN 124 AND 132),
    source_id     text NOT NULL REFERENCES data_sources (id),
    collected_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (line, name)
);
CREATE INDEX subway_stations_name_idx ON subway_stations (name);

-- 생활쓰레기 배출정보 (DATA-04, FR-014)
CREATE TABLE waste_disposal_rules (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    district_code    char(5) NOT NULL REFERENCES districts (code),
    management_area  text NOT NULL,
    target_area      text,
    waste_type       text NOT NULL CHECK (waste_type IN ('general', 'food', 'recyclable', 'bulky')),
    method           text NOT NULL CHECK (btrim(method) <> ''),
    -- 확인하지 못한 요일은 빈 배열, 시간은 NULL
    days             text[] NOT NULL DEFAULT '{}',
    start_time       time,
    end_time         time,
    uncollected_days text,
    department       text,
    department_phone text,
    base_date        date,
    source_id        text NOT NULL REFERENCES data_sources (id),
    collected_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX waste_rules_district_type_idx ON waste_disposal_rules (district_code, waste_type);

-- 학교 기본정보 (DATA-05, FR-015·016)
CREATE TABLE schools (
    id                 text PRIMARY KEY CHECK (id ~ '^[A-Za-z0-9_-]{1,40}$'),
    office_code        text NOT NULL,
    name               text NOT NULL CHECK (btrim(name) <> ''),
    level              text NOT NULL CHECK (level IN ('elementary', 'middle', 'high', 'special', 'other')),
    establishment_type text,
    coeducation        text,
    address            text NOT NULL,
    website            text CHECK (website ~ '^https?://'),
    district_code      char(5) REFERENCES districts (code),
    lat                double precision CHECK (lat BETWEEN 33 AND 39),
    lng                double precision CHECK (lng BETWEEN 124 AND 132),
    base_date          date,
    source_id          text NOT NULL REFERENCES data_sources (id),
    collected_at       timestamptz NOT NULL DEFAULT now(),
    CHECK ((lat IS NULL) = (lng IS NULL))
);
CREATE INDEX schools_level_idx ON schools (level);
CREATE INDEX schools_district_idx ON schools (district_code);
CREATE INDEX schools_location_idx ON schools (lat, lng) WHERE lat IS NOT NULL;

-- 정착 안내 문서 메타데이터 (DATA-07). 본문 조각과 임베딩은 Vector Store(ChromaDB)에 둔다.
CREATE TABLE documents (
    id             text PRIMARY KEY CHECK (id ~ '^[A-Za-z0-9_-]{1,100}$'),
    title          text NOT NULL CHECK (btrim(title) <> ''),
    provider       text NOT NULL CHECK (btrim(provider) <> ''),
    url            text NOT NULL CHECK (url ~ '^https?://'),
    district_code  char(5) REFERENCES districts (code),
    category       text NOT NULL,
    license        text,
    base_date      date,
    content_sha256 char(64) NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
    chunk_count    integer NOT NULL DEFAULT 0 CHECK (chunk_count >= 0),
    source_id      text NOT NULL REFERENCES data_sources (id),
    collected_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX documents_scope_idx ON documents (district_code, category);
COMMENT ON COLUMN documents.district_code IS 'NULL이면 부산시 전체 문서';

-- 관리자 계정 (NFR-007). 비밀번호는 해시만 저장한다. 계정은 CLI로만 만든다(초기 계정·기본 비밀번호 없음).
CREATE TABLE admin_accounts (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    username        text NOT NULL UNIQUE CHECK (username ~ '^[a-z0-9_.-]{3,50}$'),
    password_hash   text NOT NULL CHECK (password_hash LIKE 'scrypt$%'),
    is_active       boolean NOT NULL DEFAULT true,
    failed_attempts integer NOT NULL DEFAULT 0 CHECK (failed_attempts >= 0),
    locked_until    timestamptz,
    last_login_at   timestamptz,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now()
);

-- 수집·색인 작업과 실행 이력 (FR-018, UC-008)
CREATE TABLE collection_jobs (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    dataset            text NOT NULL CHECK (dataset IN ('benefits', 'rent', 'stations', 'waste', 'schools', 'documents')),
    status             text NOT NULL CHECK (status IN ('queued', 'running', 'succeeded', 'failed')),
    trigger            text NOT NULL CHECK (trigger IN ('manual', 'schedule')),
    requested_by       bigint REFERENCES admin_accounts (id) ON DELETE SET NULL,
    created_at         timestamptz NOT NULL DEFAULT now(),
    started_at         timestamptz,
    finished_at        timestamptz,
    processed_count    integer CHECK (processed_count >= 0),
    base_date          date,
    failure_code       text CHECK (failure_code ~ '^[A-Z0-9_]{1,40}$'),
    kept_existing_data boolean,
    CONSTRAINT collection_jobs_state CHECK (
        (status IN ('queued', 'running') AND finished_at IS NULL AND failure_code IS NULL AND kept_existing_data IS NULL)
        OR (status = 'succeeded' AND finished_at IS NOT NULL AND processed_count IS NOT NULL AND failure_code IS NULL AND kept_existing_data IS NULL)
        OR (status = 'failed' AND finished_at IS NOT NULL AND failure_code IS NOT NULL AND kept_existing_data IS NOT NULL)
    )
);
-- 같은 데이터 종류는 동시에 하나만 실행한다(서버 측 중복 실행 방지).
CREATE UNIQUE INDEX collection_jobs_one_active_idx ON collection_jobs (dataset) WHERE status IN ('queued', 'running');
CREATE INDEX collection_jobs_history_idx ON collection_jobs (dataset, created_at DESC);

-- 익명 답변 피드백 (FR-019). 세션·IP·사용자 식별 정보와 질문·답변 원문은 저장하지 않는다.
CREATE TABLE answer_feedback (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    message_id text NOT NULL UNIQUE CHECK (message_id ~ '^[A-Za-z0-9_-]{1,100}$'),
    helpful    boolean NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE answer_feedback IS '답변 ID별 도움 여부 1건(같은 답변의 중복·변경 정책은 API 계약 합의 전, 현재는 첫 응답만 저장)';
