-- 정착 안내 문서(DATA-07)와 벡터 색인 이력(COMP-09·11·14, FR-003·017). 열·표 추가와 출처 행 등록만 한다.

-- 정제한 본문(제목 줄은 '## '로 시작). 조각은 다시 만들 수 있지만 원문은 여기에 남겨 색인을 재현한다.
ALTER TABLE documents ADD COLUMN body text NOT NULL DEFAULT '';
ALTER TABLE documents ADD COLUMN updated_at timestamptz NOT NULL DEFAULT now();
-- 이용 조건이 바뀌거나 목록에서 빠진 문서. 행은 지우지 않고 색인에서만 제외한다.
ALTER TABLE documents ADD COLUMN withdrawn_at timestamptz;
COMMENT ON COLUMN documents.base_date IS '원문 페이지에 표시된 최종수정일·기준일. 표시가 없으면 NULL.';
COMMENT ON COLUMN documents.license IS '수집 때 원문 페이지에서 확인한 이용 조건';

-- 벡터 컬렉션 이력. 검색은 active 하나만 쓰며, 만드는 중이거나 실패한 컬렉션은 쓰지 않는다.
CREATE TABLE vector_indexes (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    collection     text NOT NULL UNIQUE CHECK (collection ~ '^[a-z0-9_-]{3,100}$'),
    embedding_model text NOT NULL,
    dimension      integer NOT NULL CHECK (dimension > 0),
    settings       jsonb NOT NULL,
    content_sha256 char(64) NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
    document_count integer CHECK (document_count >= 0),
    chunk_count    integer CHECK (chunk_count >= 0),
    status         text NOT NULL CHECK (status IN ('building', 'active', 'retired', 'failed')),
    created_at     timestamptz NOT NULL DEFAULT now(),
    activated_at   timestamptz,
    CHECK (status <> 'active' OR (activated_at IS NOT NULL AND chunk_count > 0 AND document_count > 0))
);
CREATE UNIQUE INDEX vector_indexes_one_active_idx ON vector_indexes (status) WHERE status = 'active';

UPDATE data_sources SET
    agency = '부산광역시 중구·서구·동래구(자동 수집과 변경 이용이 허용된 안내 페이지)',
    usage_terms = '페이지에 표시된 공공누리 제1유형(출처표시) 또는 제2유형(출처표시+상업적 이용금지)만 사용(2026-11-26 확인). 표시가 없거나 변경금지(제3·4유형), 자동 접근 제한인 페이지는 제외',
    update_cycle = '변경 시 수집', url = 'https://www.dongnae.go.kr/', updated_at = now()
WHERE id = 'DATA-07' AND collected_at IS NULL;

INSERT INTO data_sources (id, name, agency, usage_terms, update_cycle, url) VALUES
    ('SUPP-01', '찾기 쉬운 생활법령정보(정착 절차 보충)', '법제처',
     '영리 목적을 포함한 자유로운 활용 허용, 출처(법제처) 표시(2026-11-26 저작권 정책 확인). DATA-07과 구분되는 중앙정부 보충 자료(요구사항 변경 제안)',
     '변경 시 수집', 'https://www.easylaw.go.kr/')
ON CONFLICT (id) DO NOTHING;
