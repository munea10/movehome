-- 학교 기본정보 수집(COMP-11 DataCollector·COMP-07 SchoolInfoService, DATA-05, FR-015·016·017, NFR-010)
-- 열 추가와 출처 문구 갱신만 한다. 기존 행·열·제약은 지우거나 바꾸지 않는다.
-- 번호 0004~0008은 다른 작업 브랜치에서 쓰고 있어 0009를 쓴다(통합 전 기준 브랜치에는 중간 번호가 없을 수 있다).

-- NEIS 원문 값(학교종류명·관할조직명 등). 원천에 없으면 NULL이며 임의로 채우지 않는다.
ALTER TABLE schools ADD COLUMN kind_name text;          -- SCHUL_KND_SC_NM 원문(예: 각종학교). level은 이 값에서 정해진 것만 옮긴다.
ALTER TABLE schools ADD COLUMN jurisdiction text;       -- JU_ORG_NM 관할조직명(교육지원청)
ALTER TABLE schools ADD COLUMN address_detail text;     -- ORG_RDNDA 도로명상세주소
ALTER TABLE schools ADD COLUMN zip_code text;           -- ORG_RDNZC 도로명우편번호
ALTER TABLE schools ADD COLUMN phone text;              -- ORG_TELNO 대표 전화(기관 번호)
ALTER TABLE schools ADD COLUMN high_school_type text;   -- HS_SC_NM 고등학교구분명
-- 이후 수집에서 더 이상 제공되지 않은 학교. 행은 지우지 않고 조회에서만 제외하며, 다시 나타나면 NULL로 되돌린다.
ALTER TABLE schools ADD COLUMN withdrawn_at timestamptz;
ALTER TABLE schools ADD COLUMN updated_at timestamptz NOT NULL DEFAULT now();
COMMENT ON COLUMN schools.base_date IS '원천 수정일자(LOAD_DTM)의 날짜. 확인되지 않으면 NULL.';
COMMENT ON COLUMN schools.collected_at IS '마지막으로 원천에서 확인한 수집 시각';
COMMENT ON COLUMN schools.updated_at IS '내용이 마지막으로 바뀐 시각';
COMMENT ON COLUMN schools.lat IS 'NEIS는 좌표를 제공하지 않는다. 카카오 좌표 일괄 변환·영구 저장은 이용약관 확인·승인 전 금지(수집기는 쓰지 않는다).';
CREATE INDEX schools_active_scope_idx ON schools (district_code, level) WHERE withdrawn_at IS NULL;

-- 출처·이용 조건 갱신(2026-11-28 공식 페이지 재확인). 수집 상태 열(base_date·collected_at)은 건드리지 않는다.
UPDATE data_sources SET
    usage_terms = '이용 허락 범위 제한없음, 저작자 및 출처 표시 조건(나이스 교육정보 개방 포털 데이터셋 페이지·이용약관 제11조, 2026-11-28 확인). 부산광역시교육청(C10) 학교만 사용',
    updated_at = now()
WHERE id = 'DATA-05';
UPDATE data_sources SET
    usage_terms = '카카오 개발자 운영정책(2026-04-20 시행) 제5조: 사용자 환경 개선 목적의 캐시만 허용·최신 유지, 사전 승낙 없는 복제·데이터베이스화 금지. 서버 메모리 임시 캐시(최대 24시간)만 사용하고 DB에 저장하지 않음',
    updated_at = now()
WHERE id = 'DATA-06';
