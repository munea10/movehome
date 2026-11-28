-- DATA-04 실제 원천(지방행정 인허가 데이터 개방 CSV) 추적 항목. 0006 적용 뒤 실제 파일에서 확인한 열이다.
-- 열 추가만 한다(기존 행·다른 표 변경 없음).
ALTER TABLE waste_disposal_rules
    ADD COLUMN source_record_id   text,
    ADD COLUMN source_modified_at timestamp;
COMMENT ON COLUMN waste_disposal_rules.source_record_id IS '원천 관리번호(지방행정 인허가 데이터 개방 레코드 번호)';
COMMENT ON COLUMN waste_disposal_rules.source_modified_at IS '원천 최종수정시점(시간대 표기 없음, 원문 그대로의 현지 시각)';
COMMENT ON COLUMN waste_disposal_rules.provider_code IS '제공기관코드 또는 개방자치단체코드(행정표준기관코드)';
