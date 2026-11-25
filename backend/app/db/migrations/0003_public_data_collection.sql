-- 공공데이터 수집(COMP-11 DataCollector, DATA-01, FR-010·011·017, NFR-010)
-- 열 추가와 참조 행 등록만 한다. 기존 행·열은 지우거나 바꾸지 않는다.

-- 원천 '사용자구분' 원문. 개인 대상이 아닌 서비스를 목록에서 구분하는 데만 쓴다(자격 판단 아님). 모르면 NULL.
ALTER TABLE benefits ADD COLUMN user_types text;
-- 이후 수집에서 더 이상 제공되지 않은 서비스. 행은 지우지 않고 조회에서만 제외하며, 다시 나타나면 NULL로 되돌린다.
ALTER TABLE benefits ADD COLUMN withdrawn_at timestamptz;
COMMENT ON COLUMN benefits.base_date IS '원천 수정일시의 날짜(정보 기준일). 확인되지 않으면 NULL.';
COMMENT ON COLUMN benefits.collected_at IS '마지막으로 원천에서 확인한 수집 시각';
COMMENT ON COLUMN benefits.updated_at IS '내용이 마지막으로 바뀐 시각';

-- 마지막으로 성공한 수집 시각. NULL이면 아직 수집하지 않은 데이터다.
ALTER TABLE data_sources ADD COLUMN collected_at timestamptz;

-- 수집 결과 건수(원본·부산·신규·갱신·중복·실패 등 숫자만). 원문·오류 메시지·인증키는 넣지 않는다.
ALTER TABLE collection_jobs ADD COLUMN stats jsonb;

-- 출처·이용 조건(SRS 7장, 2026-11-25 공식 제공 페이지 확인). 수집 전이므로 base_date·collected_at은 NULL이다.
INSERT INTO data_sources (id, name, agency, usage_terms, update_cycle, url) VALUES
    ('DATA-01', '대한민국 공공서비스(혜택) 정보', '행정안전부',
     '이용허락범위 제한 없음(공공데이터포털 2026-11-25 확인). 소관 기관이 부산광역시·부산 구·군인 서비스만 사용',
     '주 1회 수집', 'https://www.data.go.kr/data/15113968/openapi.do'),
    ('DATA-02', '아파트 전월세 실거래가 자료', '국토교통부',
     '이용허락범위 제한 없음(공공데이터포털 2026-11-25 확인). 부산 16개 구·군, 최근 12개월 자료',
     '월 1회 수집', 'https://www.data.go.kr/data/15126474/openapi.do'),
    ('DATA-03', '도시철도 역정보', '부산교통공사',
     '이용허락범위 제한 없음(공공데이터포털 2026-11-25 확인)',
     '노선 변경 시 수집', 'https://www.data.go.kr/data/3077187/fileData.do'),
    ('DATA-04', '전국생활쓰레기배출정보표준데이터', '행정안전부(지방자치단체 등록)',
     '이용허락범위 제한 없음(공공데이터포털 2026-11-25 확인). 부산 구·군 자료만 사용',
     '갱신 시 수집', 'https://www.data.go.kr/data/15025450/standard.do'),
    ('DATA-05', '학교기본정보', '부산광역시교육청(NEIS 교육정보 개방 포털)',
     '이용 허락 범위 제한 없음(나이스 교육정보 개방 포털 2026-11-25 확인). 출처를 표시하여 이용',
     '학기별 1회 수집', 'https://open.neis.go.kr/portal/data/service/selectServicePage.do?infId=OPEN17020190531110010104913&infSeq=2'),
    ('DATA-06', '지도·생활시설 위치', '카카오(카카오맵 JavaScript API, 카카오 로컬 API)',
     '카카오 API 이용약관의 저장·캐시 허용 범위 확인 전. 저장·캐시하지 않음',
     NULL, 'https://apis.map.kakao.com/'),
    ('DATA-07', '정착 안내 문서', '부산광역시·부산 구·군 홈페이지',
     '문서별 공공누리 유형 확인 전. 재사용 가능한 문서만 사용 예정',
     NULL, 'https://www.busan.go.kr/')
ON CONFLICT (id) DO NOTHING;
