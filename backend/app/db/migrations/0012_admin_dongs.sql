-- 부산 행정동·관할 법정동·대표 좌표(COMP-11, FR-007). admin_dongs(0001)를 그대로 쓰고 열·관계 표·출처 행만 추가한다.

INSERT INTO data_sources (id, name, agency, usage_terms, update_cycle, url) VALUES
    ('ADM-01', '행정기관(행정동) 및 관할구역(법정동) 코드', '행정안전부',
     '공식 코드 파일(jscode). 이용 조건은 제공 페이지 확인 필요(2026-11-28 미확인). 행정동 코드와 법정동 코드를 구분해 사용',
     '변경 시', 'https://www.mois.go.kr/'),
    ('ADM-02', '행정구역 경계(행정동)', '국가데이터처(SGIS)',
     'SGIS 행정구역 통계 및 경계 자료. 이용 조건은 SGIS 이용 안내 확인 필요(2026-11-28 미확인). 행정동 대표 좌표 산출에만 사용',
     '분기', 'https://sgis.mods.go.kr/')
ON CONFLICT (id) DO NOTHING;

ALTER TABLE admin_dongs ADD COLUMN created_on date;                -- 행정안전부 생성일자
ALTER TABLE admin_dongs ADD COLUMN code_base_date date;            -- 코드 파일 기준일(jscodeYYYYMMDD)
ALTER TABLE admin_dongs ADD COLUMN sgis_code text CHECK (sgis_code ~ '^[0-9]{8}$');  -- 연결된 SGIS 통계용 행정동 코드(다른 체계)
ALTER TABLE admin_dongs ADD COLUMN location_source_id text REFERENCES data_sources (id);
ALTER TABLE admin_dongs ADD COLUMN location_base_date date;        -- 경계 자료 기준일(코드 기준일과 다르다)
ALTER TABLE admin_dongs ADD COLUMN location_method text CHECK (location_method IN ('sgis_boundary_interior_point'));
ALTER TABLE admin_dongs ADD CONSTRAINT admin_dongs_location_complete CHECK (
    (lat IS NULL AND location_source_id IS NULL AND location_base_date IS NULL AND location_method IS NULL AND sgis_code IS NULL)
    OR (lat IS NOT NULL AND location_source_id IS NOT NULL AND location_base_date IS NOT NULL AND location_method IS NOT NULL AND sgis_code IS NOT NULL)
);
COMMENT ON COLUMN admin_dongs.lat IS '공식 경계(SGIS) 안의 대표점(위도). 경계와 1:1로 연결되지 않은 행정동은 NULL(구·군청 좌표 등으로 대체하지 않음).';

-- 행정동 ↔ 관할 법정동(KIKmix). 법정동 하나가 여러 행정동에 걸칠 수 있다(N:M). 지우지 않고 원천에서 빠지면 ended_at만 남긴다.
CREATE TABLE admin_dong_legal_dongs (
    admin_code     char(10) NOT NULL REFERENCES admin_dongs (code),
    legal_code     char(10) NOT NULL CHECK (legal_code ~ '^26[0-9]{8}$'),
    legal_name     text NOT NULL CHECK (btrim(legal_name) <> ''),  -- 읍면동명 + 동리명(예: '기장읍 동부리')
    created_on     date,
    code_base_date date NOT NULL,
    ended_at       timestamptz,
    PRIMARY KEY (admin_code, legal_code)
);
CREATE INDEX admin_dong_legal_dongs_legal_idx ON admin_dong_legal_dongs (legal_code) WHERE ended_at IS NULL;

-- 수집 작업 종류에 행정동 추가(0001의 CHECK를 넓힌다. 기존 값은 그대로).
ALTER TABLE collection_jobs DROP CONSTRAINT collection_jobs_dataset_check;
ALTER TABLE collection_jobs ADD CONSTRAINT collection_jobs_dataset_check
    CHECK (dataset IN ('benefits', 'rent', 'stations', 'waste', 'schools', 'documents', 'admin_dongs'));
