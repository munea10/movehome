-- DATA-02 대체 경로: 국토교통부 실거래가 공개시스템에서 내려받은 아파트 전월세 CSV(내부 개발·검증용)와 행정동 연결.
-- 0012까지는 다른 작업 브랜치가 쓰므로 0013을 쓴다. 기존 0005의 API 표(apt_rent_transactions·apt_rent_stats)는 바꾸지 않는다.
-- API 자료와 CSV 자료는 별도 표에 두고 합산하지 않는다(같은 거래 이중 집계 방지).

INSERT INTO data_sources (id, name, agency, usage_terms, update_cycle, url) VALUES
    ('DATA-02-CSV', '아파트(전월세) 실거래가 내려받기 파일', '국토교통부 실거래가 공개시스템',
     '내부 개발·검증용 대체 자료. 공개시스템 안내: 법적 효력 없는 참고용, 외부 공개 시 신고일 기준 공식통계 사용. 사용자 공개 범위는 제공처 확인·팀 합의 전 보류. DATA-02 Open API·월별 자동 수집을 대신하지 않음',
     '수동 내려받기', 'https://rt.molit.go.kr/pt/xls/xls.do?mobileAt='),
    ('ADM-01', '행정기관(행정동) 및 관할구역(법정동) 코드', '행정안전부',
     '공식 코드 파일(jscode). 이용 조건은 제공 페이지 확인 필요. 행정동 코드와 법정동 코드를 구분해 사용',
     '변경 시', 'https://www.mois.go.kr/'),
    ('ADDR-01', '도로명주소 한글 전체분', '행정안전부(주소정보누리집)',
     '건물별 법정동·지번·행정동 코드로 거래 지번의 행정동을 확인하는 데만 사용. 이용 조건은 제공 페이지 확인 필요',
     '월', 'https://business.juso.go.kr/jst/jstAddressDownload')
ON CONFLICT (id) DO NOTHING;

-- 내려받은 파일 1개 = 스냅숏 1개. 같은 파일(SHA-256)은 다시 적재하지 않는다. 활성 스냅숏은 하나뿐이며 통계는 활성 스냅숏만으로 만든다.
CREATE TABLE apt_rent_csv_files (
    id                 bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    file_name          text NOT NULL CHECK (btrim(file_name) <> ''),
    sha256             char(64) NOT NULL UNIQUE CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    encoding           text NOT NULL,
    downloaded_at      timestamptz,                -- 파일 이름의 내려받은 시각(YYYYMMDDhhmmss, KST)
    period_start       date NOT NULL,              -- 파일 안 검색조건의 계약일자 범위
    period_end         date NOT NULL CHECK (period_start <= period_end),
    row_count          integer NOT NULL CHECK (row_count >= 1),
    identical_rows     integer NOT NULL CHECK (identical_rows >= 0),  -- 모든 열이 같은 다른 행이 있는 행 수(삭제하지 않음)
    code_file          text NOT NULL,              -- 행정동·법정동 코드 파일 이름(jscodeYYYYMMDD.zip)
    code_base_date     date NOT NULL,
    address_file       text,                       -- 도로명주소 한글 전체분 파일 이름(없으면 관할 관계만으로 연결)
    address_base_month date,                       -- 주소 DB 기준 연월(파일 이름 YYYYMM, 1일로 저장)
    address_sha256     char(64) CHECK (address_sha256 ~ '^[0-9a-f]{64}$'),
    status             text NOT NULL CHECK (status IN ('active', 'superseded')),
    loaded_at          timestamptz NOT NULL DEFAULT now(),
    job_id             uuid REFERENCES collection_jobs (id) ON DELETE SET NULL
);
CREATE UNIQUE INDEX apt_rent_csv_files_one_active ON apt_rent_csv_files (status) WHERE status = 'active';

-- 원천 행 1개 = 거래 1건. 모든 열이 같은 행도 원천 행 번호(NO)로 모두 보존한다(공식 거래 식별자가 없어 같은 계약인지 판단하지 않음).
CREATE TABLE apt_rent_csv_transactions (
    file_id              bigint NOT NULL REFERENCES apt_rent_csv_files (id),
    row_no               integer NOT NULL CHECK (row_no >= 1),
    district_code        char(5) NOT NULL REFERENCES districts (code),
    legal_dong_name      text NOT NULL CHECK (btrim(legal_dong_name) <> ''),
    legal_dong_code      char(10) CHECK (legal_dong_code ~ '^26[0-9]{8}$'),  -- 공식 법정동 이름과 같을 때만
    jibun                text NOT NULL,
    mountain             boolean NOT NULL,
    main_no              integer CHECK (main_no >= 0),  -- 숫자 지번이 아니면(블록·미정 등) NULL
    sub_no               integer CHECK (sub_no >= 0),
    apartment_name       text NOT NULL,
    housing_type         text NOT NULL CHECK (housing_type IN ('jeonse', 'monthly')),  -- 원천 '전월세구분'
    type_conflict        boolean NOT NULL,  -- 월세로 표시됐지만 월세 0원 등. 통계에서만 뺀다.
    area_m2              numeric(8, 4) NOT NULL CHECK (area_m2 > 0 AND area_m2 < 1000),
    contract_month       date NOT NULL CHECK (contract_month = date_trunc('month', contract_month)::date),
    contract_date        date NOT NULL CHECK (date_trunc('month', contract_date)::date = contract_month),
    deposit_manwon       integer NOT NULL CHECK (deposit_manwon >= 0),
    monthly_rent_manwon  integer NOT NULL CHECK (monthly_rent_manwon >= 0),
    floor                integer,
    build_year           smallint CHECK (build_year BETWEEN 1900 AND 2100),
    road_name            text,
    contract_term        text,
    contract_type        text CHECK (contract_type IN ('new', 'renewal')),
    renewal_right_used   boolean,
    prev_deposit_manwon  integer CHECK (prev_deposit_manwon >= 0),
    prev_monthly_rent_manwon integer CHECK (prev_monthly_rent_manwon >= 0),
    -- 행정동 연결: 한 거래는 많아야 한 행정동. 확정하지 못하면 사유와 함께 남긴다(삭제·복제하지 않음).
    admin_dong_code      char(10) CHECK (admin_dong_code ~ '^26[0-9]{8}$'),
    link_method          text CHECK (link_method IN ('relation_unique', 'address_db')),
    unresolved_reason    text,
    PRIMARY KEY (file_id, row_no),
    CHECK ((admin_dong_code IS NULL) = (link_method IS NULL)),
    CHECK ((admin_dong_code IS NULL) = (unresolved_reason IS NOT NULL))
);
CREATE INDEX apt_rent_csv_tx_admin_idx ON apt_rent_csv_transactions (file_id, admin_dong_code);
COMMENT ON TABLE apt_rent_csv_transactions IS 'DATA-02 대체(CSV) 아파트 전월세 거래. API 표와 합산하지 않는다. 내부 개발·검증용.';

-- 스냅숏 적재에 쓴 공식 관할 관계(KIKmix, 현재 유효). 행정동 통계의 '확정 못 한 가능 거래 수'를 셀 때 쓴다.
CREATE TABLE apt_rent_csv_relations (
    file_id    bigint NOT NULL REFERENCES apt_rent_csv_files (id),
    legal_code char(10) NOT NULL CHECK (legal_code ~ '^26[0-9]{8}$'),
    admin_code char(10) NOT NULL CHECK (admin_code ~ '^26[0-9]{8}$'),
    PRIMARY KEY (file_id, legal_code, admin_code)
);

-- 활성 스냅숏의 통계(만원). apt_rent_stats와 같은 기준(전세·월세 분리, 산술평균·중앙값·사분위, 표본 5건 미만이면 값 숨김).
-- area_key: 구·군 ''(scope district) | 법정동 이름(scope legal_dong) | 행정동 코드(scope admin_dong, 연결된 거래만).
CREATE TABLE apt_rent_csv_stats (
    file_id          bigint NOT NULL REFERENCES apt_rent_csv_files (id),
    scope            text NOT NULL CHECK (scope IN ('district', 'legal_dong', 'admin_dong')),
    district_code    char(5) NOT NULL REFERENCES districts (code),
    area_key         text NOT NULL,
    housing_type     text NOT NULL CHECK (housing_type IN ('jeonse', 'monthly')),
    contract_scope   text NOT NULL CHECK (contract_scope IN ('all', 'new')),
    area_band        text NOT NULL CHECK (area_band IN ('all', 'le60', '60to85', 'gt85')),
    sample_count     integer NOT NULL CHECK (sample_count >= 1),
    sample_level     text NOT NULL CHECK (sample_level IN ('insufficient', 'low', 'ok')),
    deposit_avg      numeric(12, 1),
    monthly_avg      numeric(12, 1),
    deposit_median   numeric(12, 1),
    monthly_median   numeric(12, 1),
    deposit_p25      numeric(12, 1),
    deposit_p75      numeric(12, 1),
    monthly_p25      numeric(12, 1),
    monthly_p75      numeric(12, 1),
    -- 행정동 통계의 완전성: 이 행정동에 속할 수도 있지만 확정하지 못한 같은 유형 거래 수. 0보다 크면 일부 거래만 반영한 통계다.
    possible_unlinked integer CHECK (possible_unlinked >= 0),
    window_start     date NOT NULL,
    window_end       date NOT NULL,
    latest_contract  date NOT NULL,
    computed_at      timestamptz NOT NULL,
    PRIMARY KEY (file_id, scope, district_code, area_key, housing_type, contract_scope, area_band),
    CHECK ((scope = 'district') = (area_key = '')),
    CHECK ((scope = 'admin_dong') = (possible_unlinked IS NOT NULL)),
    CHECK ((sample_level = 'insufficient') = (deposit_avg IS NULL)),
    CHECK ((sample_level = 'insufficient') = (deposit_median IS NULL)),
    CHECK (housing_type = 'monthly' OR (monthly_avg IS NULL AND monthly_median IS NULL))
);

-- 수집 작업 종류 추가(0001의 CHECK를 넓힌다). 다른 브랜치 0012의 admin_dongs도 함께 허용해 통합 순서와 관계없이 맞게 한다.
ALTER TABLE collection_jobs DROP CONSTRAINT collection_jobs_dataset_check;
ALTER TABLE collection_jobs ADD CONSTRAINT collection_jobs_dataset_check
    CHECK (dataset IN ('benefits', 'rent', 'stations', 'waste', 'schools', 'documents', 'admin_dongs', 'rent_csv'));
