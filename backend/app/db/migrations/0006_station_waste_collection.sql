-- DATA-03 도시철도 역정보·DATA-04 생활쓰레기 배출정보 수집(COMP-11 DataCollector, FR-008·009·014·017, NFR-010)
-- 번호: 0004(feature/settlement-rag 문서·색인), 0005(feature/public-data-rent 전월세) 다음. 서로 다른 표만 다루므로 적용 순서와 무관하다.
-- 0001의 subway_stations·waste_disposal_rules를 재사용해 열만 추가·완화한다(두 표는 지금까지 어떤 수집기도 채우지 않았다).
-- 기존 행·다른 표(혜택·전월세·문서)는 바꾸지 않는다.

-- ── 원천 파일 기록(수집마다 받은 공식 파일의 출처·해시·건수) ─────────────────────────────────────
CREATE TABLE public_data_files (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_id        text NOT NULL REFERENCES data_sources (id),
    job_id           uuid REFERENCES collection_jobs (id) ON DELETE SET NULL,
    download_url     text NOT NULL CHECK (download_url ~ '^https?://'),
    file_name        text NOT NULL CHECK (btrim(file_name) <> ''),
    sha256           char(64) NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    size_bytes       bigint NOT NULL CHECK (size_bytes > 0),
    encoding         text,
    source_base_date date,
    downloaded_at    timestamptz NOT NULL,
    row_count        integer NOT NULL CHECK (row_count >= 0),
    stats            jsonb,
    recorded_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX public_data_files_source_idx ON public_data_files (source_id, recorded_at DESC);
COMMENT ON TABLE public_data_files IS '수집에 실제 사용한 공식 원천 파일. 원천 파일 자체는 저장소 밖(data/raw, Git 제외)에 보관한다.';

-- ── DATA-03 도시철도역 ───────────────────────────────────────────────────────────────────────
-- 좌표를 확인하지 못한 역도 행으로 남기고 coord_status='unverified', 좌표 NULL로 구분한다(좌표를 만들지 않는다).
ALTER TABLE subway_stations ALTER COLUMN lat DROP NOT NULL;
ALTER TABLE subway_stations ALTER COLUMN lng DROP NOT NULL;
ALTER TABLE subway_stations ADD CONSTRAINT subway_stations_latlng_pair CHECK ((lat IS NULL) = (lng IS NULL));
ALTER TABLE subway_stations
    ADD COLUMN operator        text CHECK (operator IN ('BTC', 'KORAIL', 'BGL')),
    ADD COLUMN operator_name   text,
    ADD COLUMN line_code       text CHECK (line_code ~ '^[A-Z0-9]{3,10}$'),
    ADD COLUMN scope           text CHECK (scope IN ('core', 'adjacent', 'extended')),
    ADD COLUMN station_no      text,
    ADD COLUMN std_station_no  text,
    ADD COLUMN name_en         text,
    ADD COLUMN address         text,
    ADD COLUMN phone           text,
    ADD COLUMN transfer_lines  text[] NOT NULL DEFAULT '{}',
    ADD COLUMN transfer_group  text,
    ADD COLUMN coord_status    text CHECK (coord_status IN ('verified', 'unverified')),
    ADD COLUMN coord_match     text CHECK (coord_match IN ('line_number_name', 'line_name_address', 'same_source')),
    ADD COLUMN coord_source_id text REFERENCES data_sources (id),
    ADD COLUMN coord_base_date date,
    ADD COLUMN base_date       date,
    ADD COLUMN source_issue    text,
    ADD COLUMN updated_at      timestamptz NOT NULL DEFAULT now();
ALTER TABLE subway_stations ADD CONSTRAINT subway_stations_coord_state CHECK (
    coord_status IS NULL
    OR (coord_status = 'verified' AND lat IS NOT NULL AND coord_match IS NOT NULL AND coord_source_id IS NOT NULL)
    OR (coord_status = 'unverified' AND lat IS NULL AND coord_match IS NULL)
);
CREATE INDEX subway_stations_location_idx ON subway_stations (lat, lng) WHERE lat IS NOT NULL;
CREATE INDEX subway_stations_group_idx ON subway_stations (transfer_group) WHERE transfer_group IS NOT NULL;
COMMENT ON COLUMN subway_stations.scope IS 'core: DATA-03 부산교통공사 1~4호선 중 부산 소재 역. adjacent: 부산교통공사 운영 부산 밖 역(2호선 양산 구간). extended: 표준데이터의 부산 소재 동해선(한국철도공사)·부산김해경전철 역(부산 밖 역은 저장하지 않음)';
COMMENT ON COLUMN subway_stations.station_no IS '원천 역번호 원문(부산교통공사 파일 또는 표준데이터)';
COMMENT ON COLUMN subway_stations.std_station_no IS '좌표를 연결한 전국도시철도역사정보표준데이터의 역번호';
COMMENT ON COLUMN subway_stations.transfer_group IS '같은 환승역(역명이 같고 표준데이터 환승 정보가 서로를 가리키는 역)의 묶음 키. 역명만 같으면 묶지 않는다';

-- ── DATA-04 생활쓰레기 배출 규칙 ─────────────────────────────────────────────────────────────
-- 원천 1행(관리구역) × 배출 종류마다 1행. 원문 문구·요일·시간·예외 조건을 그대로 보존하고, 해석한 요일·시각은 확실할 때만 채운다.
ALTER TABLE waste_disposal_rules DROP CONSTRAINT waste_disposal_rules_waste_type_check;
ALTER TABLE waste_disposal_rules ADD CONSTRAINT waste_disposal_rules_waste_type_check
    CHECK (waste_type IN ('general', 'food', 'recyclable', 'temporary_bulk', 'bulky'));
ALTER TABLE waste_disposal_rules ALTER COLUMN method DROP NOT NULL;
ALTER TABLE waste_disposal_rules DROP CONSTRAINT waste_disposal_rules_method_check;
ALTER TABLE waste_disposal_rules ADD CONSTRAINT waste_disposal_rules_method_check CHECK (method IS NULL OR btrim(method) <> '');
ALTER TABLE waste_disposal_rules
    ADD COLUMN zone_key        char(64) CHECK (zone_key ~ '^[0-9a-f]{64}$'),
    ADD COLUMN sido_name       text,
    ADD COLUMN sigungu_name    text,
    ADD COLUMN place_type      text,
    ADD COLUMN place           text,
    ADD COLUMN days_raw        text,
    ADD COLUMN days_parsed     boolean NOT NULL DEFAULT false,
    ADD COLUMN start_time_raw  text,
    ADD COLUMN end_time_raw    text,
    ADD COLUMN provider_code   text,
    ADD COLUMN provider_name   text,
    ADD COLUMN updated_at      timestamptz NOT NULL DEFAULT now();
CREATE UNIQUE INDEX waste_rules_zone_type_idx ON waste_disposal_rules (zone_key, waste_type) WHERE zone_key IS NOT NULL;
COMMENT ON COLUMN waste_disposal_rules.days IS '배출 요일(주민이 내놓는 요일, 수거 요일 아님). mon~sun 코드. 원문을 확실히 해석한 경우만 채우고 아니면 빈 배열';
COMMENT ON COLUMN waste_disposal_rules.days_raw IS '원천 배출요일 원문(예외 조건 포함)';
COMMENT ON COLUMN waste_disposal_rules.uncollected_days IS '원천 미수거일 원문';
COMMENT ON COLUMN waste_disposal_rules.zone_key IS '구·군·관리구역·대상지역·배출장소유형·배출장소의 해시(관리구역별 규칙 구분)';

-- ── 출처·이용 조건(2026-11-28 공식 제공 페이지 재확인) ─────────────────────────────────────────
UPDATE data_sources SET
    name = '도시철도 역명정보',
    usage_terms = '이용허락범위 제한 없음(공공데이터포털 3077187, 2026-11-28 확인). 부산교통공사 1~4호선. 좌표는 전국도시철도역사정보표준데이터로 보충',
    update_cycle = '노선 변경 시 수집(원천 연간 갱신)', updated_at = now()
WHERE id = 'DATA-03';
UPDATE data_sources SET
    usage_terms = '이용허락범위 제한 없음(공공데이터포털 15025450, 2026-11-28 확인). 부산광역시 구·군 자료만 사용. 원천 파일은 지방행정 인허가 데이터 개방(file.localdata.go.kr)에서 제공',
    update_cycle = '원천 갱신 시 수집(원천 수시 갱신)', updated_at = now()
WHERE id = 'DATA-04';
INSERT INTO data_sources (id, name, agency, usage_terms, update_cycle, url) VALUES
    ('DATA-03-STD', '전국도시철도역사정보표준데이터(역 좌표·동해선·부산김해경전철)', '국가철도공단(레일포털)',
     '이용허락범위 제한 없음(공공데이터포털 15013205, 2026-11-28 확인). 부산교통공사 역의 위도·경도 보충과 부산 내 동해선·부산김해경전철 역에만 사용',
     '노선 변경 시 수집(원천 연간 갱신)', 'https://www.data.go.kr/data/15013205/standard.do')
ON CONFLICT (id) DO NOTHING;
