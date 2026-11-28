-- 학교 주소 미확인·좌표 검토(DATA-05 독립 검증 S3·S4). 0009·0010은 그대로 두고 제약 완화·열 추가만 한다.

-- S4: 공식 학교 코드가 있으면 주소가 없어도 저장한다(실제 원천: 한국과학영재학교 등 도로명주소 null 7곳). 빈 문자열은 허용하지 않는다.
ALTER TABLE schools ALTER COLUMN address DROP NOT NULL;
ALTER TABLE schools ADD CONSTRAINT schools_address_not_blank CHECK (address IS NULL OR btrim(address) <> '');
-- 주소·구·군 확인 상태를 명시한다: missing(원천에 주소 없음) | district_unknown(주소는 있으나 부산 구·군을 읽지 못함) | confirmed
ALTER TABLE schools ADD COLUMN address_status text GENERATED ALWAYS AS (
    CASE WHEN address IS NULL THEN 'missing' WHEN district_code IS NULL THEN 'district_unknown' ELSE 'confirmed' END
) STORED;

-- S3: 같은 학교·같은 주소인데 새 위치 자료의 좌표가 기준 거리보다 멀리 바뀌면 자동 반영하지 않고 검토 대상으로 남긴다.
-- 기존 좌표·좌표 출처 열은 그대로 두고, 새 파일이 제시한 값만 아래 열에 기록한다.
ALTER TABLE schools ADD COLUMN location_review text CHECK (location_review IN ('COORDINATE_JUMP'));
ALTER TABLE schools ADD COLUMN location_review_lat double precision CHECK (location_review_lat BETWEEN 33 AND 39);
ALTER TABLE schools ADD COLUMN location_review_lng double precision CHECK (location_review_lng BETWEEN 124 AND 132);
ALTER TABLE schools ADD COLUMN location_review_record_id text;
ALTER TABLE schools ADD COLUMN location_review_shift_m integer CHECK (location_review_shift_m >= 0);
ALTER TABLE schools ADD COLUMN location_review_at timestamptz;
ALTER TABLE schools ADD CONSTRAINT schools_location_review_complete CHECK (
    (location_review IS NULL AND location_review_lat IS NULL AND location_review_lng IS NULL AND location_review_record_id IS NULL
        AND location_review_shift_m IS NULL AND location_review_at IS NULL)
    OR (location_review IS NOT NULL AND location_review_lat IS NOT NULL AND location_review_lng IS NOT NULL
        AND location_review_record_id IS NOT NULL AND location_review_shift_m IS NOT NULL AND location_review_at IS NOT NULL
        AND lat IS NOT NULL)
);
COMMENT ON COLUMN schools.founded_on IS 'NEIS 설립일. 조회 시점(KST)보다 미래면 개교 예정으로 보고 운영 학교 반경 조회에서 뺀다. 설립일로 폐교를 추정하지 않는다.';
