-- DATA-02 아파트 전월세 실거래가 수집·통계(COMP-11 DataCollector, COMP-06 NeighborhoodRecommender 입력, FR-007·009)
-- 0004는 feature/settlement-rag(미병합)가 쓰므로 0005를 쓴다. 기존 테이블·행은 지우거나 바꾸지 않는다.
--
-- 0001의 rent_transactions·rent_stats는 쓰지 않는다(행 0건, 삭제하지 않음).
-- - rent_transactions의 자연키 UNIQUE는 동·호 정보가 없는 원천에서 실제로 서로 다른 같은 조건의 계약 2건을 1건으로 합친다.
-- - rent_stats는 월별·평균만이라 표본이 작은 법정동에서 왜곡되고 중앙값·표본 수준·전용면적·신규/갱신을 구분하지 않는다.
-- 정리(삭제) 여부는 팀 합의 뒤 별도 마이그레이션으로 정한다.

-- 원천 거래 1건. 원천은 법정동(시군구 코드 + 읍면동 이름) 단위이며 행정동은 공식 근거로 연결할 때만 채운다.
CREATE TABLE apt_rent_transactions (
    id                      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    district_code           char(5) NOT NULL REFERENCES districts (code),
    -- 수집 요청 단위(계약 연월). 같은 (구·군, 연월)은 한 번에 통째로 바뀐다.
    contract_month          date NOT NULL CHECK (contract_month = date_trunc('month', contract_month)::date),
    -- 같은 (구·군, 연월) 안에서 원천 순서와 무관한 정렬 순번(같은 조건의 계약이 여러 건이어도 모두 보존).
    seq                     integer NOT NULL CHECK (seq >= 1),
    legal_dong_name         text NOT NULL CHECK (btrim(legal_dong_name) <> ''),
    -- 원천이 법정동 코드(읍면동 5자리)를 주면 시군구 코드와 합친 10자리. 주지 않으면 NULL(추정하지 않음).
    legal_dong_code         char(10) CHECK (legal_dong_code ~ '^26[0-9]{8}$'),
    -- 공식 매핑(도로명주소 건물 DB 등)으로 확인한 행정동만. 수집기는 채우지 않는다.
    admin_dong_code         char(10) CHECK (admin_dong_code ~ '^26[0-9]{8}$'),
    jibun                   text,
    apartment_name          text NOT NULL CHECK (btrim(apartment_name) <> ''),
    -- 원천 단지 일련번호(aptSeq, 선택 항목). 모르면 NULL.
    apt_seq                 text CHECK (apt_seq ~ '^[0-9A-Za-z_-]{1,40}$'),
    contract_date           date NOT NULL CHECK (date_trunc('month', contract_date)::date = contract_month),
    -- 원천 단위 만원. 월세 0이면 전세, 1 이상이면 월세(보증부 월세·반전세 포함).
    deposit_manwon          integer NOT NULL CHECK (deposit_manwon >= 0),
    monthly_rent_manwon     integer NOT NULL CHECK (monthly_rent_manwon >= 0),
    housing_type            text NOT NULL GENERATED ALWAYS AS (CASE WHEN monthly_rent_manwon = 0 THEN 'jeonse' ELSE 'monthly' END) STORED,
    -- 전용면적(excluUseAr)은 공식 기술문서상 선택 항목이다. 비었거나 읽을 수 없으면 NULL(면적 구간 통계에서만 빠짐).
    area_m2                 numeric(8, 2) CHECK (area_m2 > 0 AND area_m2 < 1000),
    floor                   integer CHECK (floor BETWEEN -20 AND 200),
    build_year              smallint CHECK (build_year BETWEEN 1900 AND 2100),
    -- 원천 원문 값(신규·갱신 / 계약기간 / 갱신요구권 사용). 모르면 NULL.
    contract_type           text CHECK (contract_type IN ('new', 'renewal')),
    contract_term           text,
    renewal_right_used      boolean,
    prev_deposit_manwon     integer CHECK (prev_deposit_manwon >= 0),
    prev_monthly_rent_manwon integer CHECK (prev_monthly_rent_manwon >= 0),
    source_id               text NOT NULL REFERENCES data_sources (id),
    collected_at            timestamptz NOT NULL,
    UNIQUE (district_code, contract_month, seq),
    CHECK (contract_month >= DATE '2006-01-01')
);
CREATE INDEX apt_rent_tx_window_idx ON apt_rent_transactions (district_code, legal_dong_name, contract_month);
CREATE INDEX apt_rent_tx_type_idx ON apt_rent_transactions (housing_type, contract_month);
COMMENT ON TABLE apt_rent_transactions IS 'DATA-02 국토교통부 아파트 전월세 실거래(법정동 단위). 아파트만이며 모든 주택 유형의 시세가 아니다.';

-- (구·군, 계약 연월) 단위 수집 상태. 행이 없으면 아직 수집하지 않았거나 실패한 것이고,
-- row_count = 0 인 행은 원천이 '거래 없음'으로 정상 응답한 것이다(실패와 구분).
CREATE TABLE apt_rent_partitions (
    district_code  char(5) NOT NULL REFERENCES districts (code),
    contract_month date NOT NULL CHECK (contract_month = date_trunc('month', contract_month)::date),
    -- 원천 결과 코드. '000' = 정상(0건이면 거래 없음), '03' = No Data 오류 코드로 응답(정상 0건과 구분해 기록).
    result_code    text NOT NULL CHECK (result_code IN ('000', '03')),
    row_count      integer NOT NULL CHECK (row_count >= 0),
    -- 형식이 잘못돼 저장하지 않은 원천 행 수(원천 전체 = 저장 + 제외)
    invalid_count  integer NOT NULL CHECK (invalid_count >= 0),
    source_total   integer NOT NULL CHECK (source_total >= 0),
    content_sha256 char(64) NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
    collected_at   timestamptz NOT NULL,
    job_id         uuid REFERENCES collection_jobs (id) ON DELETE SET NULL,
    PRIMARY KEY (district_code, contract_month),
    CHECK (row_count + invalid_count = source_total),
    CHECK (result_code = '000' OR source_total = 0)
);

-- 동네 비교·추천용 통계(최근 12개월 창). 전세·월세를 섞지 않고, 월세는 보증금과 월세를 따로 낸다.
-- 표본이 MIN_SAMPLE 미만이면 평균·중앙값·사분위를 NULL로 두고 sample_level = 'insufficient'.
CREATE TABLE apt_rent_stats (
    scope            text NOT NULL CHECK (scope IN ('district', 'legal_dong')),
    district_code    char(5) NOT NULL REFERENCES districts (code),
    -- scope = 'district'면 '' (구·군 전체)
    legal_dong_name  text NOT NULL,
    housing_type     text NOT NULL CHECK (housing_type IN ('jeonse', 'monthly')),
    contract_scope   text NOT NULL CHECK (contract_scope IN ('all', 'new')),
    area_band        text NOT NULL CHECK (area_band IN ('all', 'le60', '60to85', 'gt85')),
    sample_count     integer NOT NULL CHECK (sample_count >= 1),
    sample_level     text NOT NULL CHECK (sample_level IN ('insufficient', 'low', 'ok')),
    -- 산술 평균(FR-009 '평균 전월세 실거래가', API 계약 avgDeposit·avgMonthly). 같은 묶음의 중앙값·사분위와 함께 제공한다.
    deposit_avg      numeric(12, 1),
    monthly_avg      numeric(12, 1),
    deposit_p25      numeric(12, 1),
    deposit_median   numeric(12, 1),
    deposit_p75      numeric(12, 1),
    monthly_p25      numeric(12, 1),
    monthly_median   numeric(12, 1),
    monthly_p75      numeric(12, 1),
    area_median_m2   numeric(8, 2),
    window_start     date NOT NULL,
    window_end       date NOT NULL,
    -- 이 묶음에서 가장 늦은 계약일(실제 데이터 기준일)
    latest_contract  date NOT NULL,
    computed_at      timestamptz NOT NULL,
    PRIMARY KEY (scope, district_code, legal_dong_name, housing_type, contract_scope, area_band),
    CHECK ((scope = 'district') = (legal_dong_name = '')),
    CHECK (window_start <= window_end),
    CHECK ((sample_level = 'insufficient') = (deposit_median IS NULL)),
    CHECK ((sample_level = 'insufficient') = (deposit_avg IS NULL)),
    CHECK (housing_type = 'monthly' OR (monthly_avg IS NULL AND monthly_p25 IS NULL AND monthly_median IS NULL AND monthly_p75 IS NULL)),
    CHECK (housing_type = 'jeonse' OR sample_level = 'insufficient' OR (monthly_median IS NOT NULL AND monthly_avg IS NOT NULL))
);
COMMENT ON TABLE apt_rent_stats IS 'DATA-02 최근 12개월 아파트 전월세 통계(만원). 전세·월세 분리, 평균·중앙값·사분위를 함께 제공.';

-- 통계를 만든 창과 기준(마지막 성공 수집 1건). 비어 있으면 통계가 아직 없다.
CREATE TABLE apt_rent_stats_runs (
    id               smallint PRIMARY KEY CHECK (id = 1),
    window_start     date NOT NULL,
    window_end       date NOT NULL,
    latest_contract  date,
    transaction_count integer NOT NULL CHECK (transaction_count >= 0),
    missing_partitions integer NOT NULL CHECK (missing_partitions >= 0),
    computed_at      timestamptz NOT NULL,
    job_id           uuid REFERENCES collection_jobs (id) ON DELETE SET NULL
);

UPDATE data_sources
SET usage_terms = '이용허락범위 제한 없음(공공데이터포털 2026-11-28 재확인, 무료·자동승인). 부산 16개 구·군 최근 12개월 아파트 자료만이며 다른 주택 유형의 시세를 대표하지 않음',
    updated_at = now()
WHERE id = 'DATA-02';
