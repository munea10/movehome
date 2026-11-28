-- DATA-04 원천 관리번호 1개 = 관리구역 1곳(배출 종류별 1행). 같은 관리번호를 다른 관리구역이 쓰지 못하게 한다.
-- 인덱스 추가만 한다(0007은 이미 적용된 스키마가 있어 바꾸지 않음).
CREATE UNIQUE INDEX waste_rules_source_record_idx
    ON waste_disposal_rules (source_id, source_record_id, waste_type) WHERE source_record_id IS NOT NULL;
