-- 관리자 색인 작업(FR-018 '수집·색인 실행'): 혜택 근거 색인(DATA-01)과 정착 문서 색인(DATA-07)을 수집 이력에 남긴다.
-- 제약 조건의 허용 값만 넓힌다. 기존 행·다른 표는 바꾸지 않는다.
ALTER TABLE collection_jobs DROP CONSTRAINT collection_jobs_dataset_check;
ALTER TABLE collection_jobs ADD CONSTRAINT collection_jobs_dataset_check
    CHECK (dataset IN ('benefits', 'rent', 'stations', 'waste', 'schools', 'documents', 'admin_dongs', 'rent_csv',
                       'benefits_index', 'documents_index'));
