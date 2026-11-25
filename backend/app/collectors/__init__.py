"""DataCollector(COMP-11). 공식 공공데이터를 미리 수집·정제해 RDB에 적재한다(사용자 요청마다 외부 API를 부르지 않는다)."""


class CollectError(Exception):
    """수집 실패. code는 collection_jobs.failure_code에 남기는 고정 코드이며, 인증키·요청 URL·응답 원문은 담지 않는다."""

    def __init__(self, code: str, stats: dict[str, int] | None = None):
        super().__init__(code)
        self.code = code
        self.stats = stats or {}  # 원인 파악용 건수(숫자만)
