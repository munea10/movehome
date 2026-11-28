-- 학교 좌표 연결(DATA-05, FR-015·016): 전국초중등학교위치표준데이터 → NEIS 학교. 0009는 그대로 두고 열·출처 행만 추가한다.

-- NEIS 설립일(FOND_YMD). 미래 날짜면 개교 예정 학교다. 원천에 없으면 NULL.
ALTER TABLE schools ADD COLUMN founded_on date;

-- 좌표의 출처. 학교 기본정보 기준일(base_date)과 따로 둔다. 좌표가 없으면 모두 NULL.
ALTER TABLE schools ADD COLUMN location_source_id text REFERENCES data_sources (id);
ALTER TABLE schools ADD COLUMN location_record_id text CHECK (location_record_id ~ '^[A-Za-z0-9]{1,20}$');  -- 위치 자료의 학교ID
ALTER TABLE schools ADD COLUMN location_base_date date;           -- 위치 자료 데이터기준일자
ALTER TABLE schools ADD COLUMN location_address text;             -- 연결 근거가 된 NEIS 도로명주소(주소가 바뀌면 좌표를 다시 확인해야 한다)
ALTER TABLE schools ADD COLUMN location_file_sha256 char(64) CHECK (location_file_sha256 ~ '^[0-9a-f]{64}$');
ALTER TABLE schools ADD COLUMN location_linked_at timestamptz;
ALTER TABLE schools ADD CONSTRAINT schools_location_complete CHECK (
    (lat IS NULL AND location_source_id IS NULL AND location_record_id IS NULL AND location_base_date IS NULL
        AND location_address IS NULL AND location_file_sha256 IS NULL AND location_linked_at IS NULL)
    OR (lat IS NOT NULL AND location_source_id IS NOT NULL AND location_record_id IS NOT NULL AND location_base_date IS NOT NULL
        AND location_address IS NOT NULL AND location_file_sha256 IS NOT NULL AND location_linked_at IS NOT NULL)
);
-- 위치 자료 한 행은 학교 하나에만 연결한다.
CREATE UNIQUE INDEX schools_location_record_idx ON schools (location_source_id, location_record_id) WHERE location_record_id IS NOT NULL;
COMMENT ON COLUMN schools.lat IS '위도(WGS84로 추정). 전국초중등학교위치표준데이터에서 학교명·학교급·구·군·도로명주소가 모두 맞을 때만 채운다. 카카오 좌표는 저장하지 않는다.';

INSERT INTO data_sources (id, name, agency, usage_terms, update_cycle, url) VALUES
    ('DATA-05-LOC', '전국초중등학교위치표준데이터', '한국교육시설안전원(소관 교육부)',
     '공공데이터포털 무료 제공. 데이터셋 페이지에 이용허락범위가 따로 적혀 있지 않음(2026-11-28 확인, 포털 이용 정책 확인 필요). 학교 좌표 연결에만 사용',
     '수시(원천), 학교 수집 후 연결', 'https://www.data.go.kr/data/15021148/standard.do')
ON CONFLICT (id) DO NOTHING;
