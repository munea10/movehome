"""이용 조건을 확인하지 못한 자료의 격리(C-1, NFR-010).

- 서비스 본문(service_body): 저장 원본에서 이용 조건을 확인하지 못한 제3자 자료 부분(grounding.third_party_lines)을 뺀 본문.
  문서 분할·로컬 임베딩·새 색인·인용 단위·주변 문맥·외부 AI 요청·답변은 모두 이 본문만 쓴다. 원본(documents.body)은 권리 검토용으로 DB에 그대로 둔다.
- 보류 문서(HELD): 지금 저장된 본문의 이용 조건을 다시 확인할 근거(보관 원본)가 없는 문서. 새 색인에 넣지 않고 검색·답변에도 쓰지 않는다.
  현재 공식 페이지의 이용허락이 저장 본문에도 같다고 가정하지 않는다. 다시 수집해 확인한 뒤에만 보류를 푼다(B 확인).
- 수동 확인 대기(LICENSE_PENDING, H6 4차): 이전 규칙으로 자동 승인됐지만, 페이지가 외부 스타일시트를 연결해 이용허락 표시가
  실제로 보이는지 정적 HTML만으로 확정할 수 없는 문서. 사람이 확인한 기록(LICENSE_REVIEWS)이 지금 저장된 버전과 맞을 때만 쓴다.
- 수동 확인 기록(LICENSE_REVIEWS): 사람이 실제 화면에서 확인한 것만 넣는다(추정·일괄 승인 금지). 기록은 문서 ID·대상 URL·
  확인한 원문 버전(저장 본문의 SHA-256)·이용허락 유형·근거에 묶인다. 본문이 바뀌면(다시 수집) 그 기록은 더 맞지 않으므로 다시 확인해야 한다.
- 이미 만든 이전 색인(버전 정보 없음)에는 격리 대상이 임베딩돼 있다. 그런 조각은 검색 결과에서 뺀다(새 색인 적용 전 임시 차단).
"""
from dataclasses import dataclass
from datetime import date
from typing import Literal

from app.grounding import third_party_lines

HELD: dict[str, str] = {
    "d07-junggu-000000101004001000": "보관 원본 HTML이 없어 저장 본문의 이용허락을 새 규칙으로 다시 확인하지 못함(중구 여권)",
    "d07-seogu-000000102004002006": "보관 원본 HTML이 없어 저장 본문의 이용허락을 새 규칙으로 다시 확인하지 못함(서구 생활쓰레기)",
}


@dataclass(frozen=True)
class LicenseReview:
    """사람이 실제 화면에서 이용허락 표시를 확인한 기록."""

    document_id: str
    url: str
    content_sha256: str  # 확인한 원문 버전(수집한 본문의 SHA-256 = documents.content_sha256)
    license_type: Literal["1", "2"]
    basis: str  # 근거(어디에서 무엇을 보았는지)
    reviewed_on: date
    reviewer: str  # 역할 이름(개인정보를 적지 않는다)


# 외부 스타일시트 때문에 자동 승인할 수 없는 저장 문서(2026-11-28, 보관 원본 30건의 본문 해시가 개발 DB와 모두 일치함을 확인한 뒤 판정).
# 동래구 페이지는 외부 스타일시트 5개, 중구 7개, 서구 14개를 연결한다(위 HELD 2건도 같지만 그쪽 사유로 계속 제외).
_EXTERNAL_CSS = "페이지가 외부 스타일시트를 연결해 이용허락 표시가 실제로 보이는지 정적 HTML로 확정할 수 없음(사람 확인 필요)"
LICENSE_PENDING: dict[str, str] = {
    doc: _EXTERNAL_CSS
    for doc in (
        "d07-dongnae-000000105009001002", "d07-dongnae-000000105009001006", "d07-dongnae-000000105009001007", "d07-dongnae-000000105009001008",
        "d07-dongnae-000000105009001003", "d07-dongnae-000000105009001004", "d07-dongnae-000000102002005000", "d07-dongnae-000000102002004000",
        "d07-dongnae-000000105010002003", "d07-dongnae-000000105007003006", "d07-dongnae-000000105007003008", "d07-dongnae-000000105007002003",
        "d07-dongnae-000000102005003000", "d07-dongnae-000000102005004000", "d07-dongnae-000000105004001001", "d07-dongnae-000000105004001002",
        "d07-dongnae-000000105004004003",
        "d07-junggu-000000109001001000", "d07-junggu-000000111001002000", "d07-junggu-000000111005000000", "d07-junggu-000000110002005000",
        "d07-junggu-000000110002008000", "d07-junggu-000000112003002000",
        "d07-seogu-000000101001006000", "d07-seogu-000000101001002000", "d07-seogu-000000102006001000", "d07-seogu-000000102003004000",
        "d07-seogu-000000102006012000",
    )
}

# 사람이 확인한 기록만 넣는다. 지금은 확인 기록이 없다.
LICENSE_REVIEWS: dict[str, LicenseReview] = {}


def review_matches(document_id: str, url: str | None, content_sha256: str | None, license_type: str | None = None) -> bool:
    """이 문서의 이 버전(본문 해시)·URL·유형을 사람이 확인한 기록이 있는지. 하나라도 모르거나 다르면 False."""
    review = LICENSE_REVIEWS.get(document_id)
    if review is None or content_sha256 is None or url is None:
        return False
    return (
        review.document_id == document_id and review.url == url and review.content_sha256 == content_sha256
        and review.license_type in ("1", "2") and (license_type is None or review.license_type == license_type)
        and bool(review.basis.strip())
    )


def _stored_type(license_name: str | None) -> str | None:
    for kind in ("1", "2"):
        if license_name and f"제{kind}유형" in license_name:
            return kind
    return None


def service_body(body: str) -> str:
    """제3자 자료 줄을 뺀 본문(줄 위치는 빈 줄로 남겨 원본 줄 번호와 맞춘다)."""
    lines = body.split("\n")
    foreign = third_party_lines([line.strip() for line in lines])
    return "\n".join("" if i in foreign else line for i, line in enumerate(lines))


def quarantined_text(body: str) -> list[str]:
    """격리한 줄의 원문(이전 색인의 조각에 들어 있는지 확인하는 데 쓴다)."""
    raw = [line.strip() for line in body.split("\n")]
    return [raw[i] for i in sorted(third_party_lines(raw)) if raw[i]]


def allowed_lines(body: str) -> list[str]:
    """서비스 본문의 줄(제목 표시 '## ' 제외). 이전 색인 조각의 줄이 이 안에 있으면 사용 가능한 문구다."""
    return [line.strip().removeprefix("## ") for line in service_body(body).split("\n") if line.strip()]


def touches_quarantine(text: str, quarantined: list[str], allowed: list[str]) -> bool:
    """이전 색인 조각이 격리한 줄을 (일부라도) 담았는지.

    조각의 각 줄은 본문 한 줄이거나 긴 줄을 문장·낱말 단위로 나눈 조각이고, 앞 조각과의 겹침도 줄 단위다(chunking.split_document).
    그래서 조각의 어떤 줄이 격리 줄의 일부이면서 사용 가능한 줄(서비스 본문·제목)의 일부가 아니면 격리 본문이다.
    글자 수 기준을 쓰지 않는다: 짧게 잘린 꼬리도 잡고, 법률 이름·주소처럼 사용 가능한 줄에도 있는 문구만 겹친 정상 조각은 빼지 않는다
    (12자 창 방식은 개발 색인에서 정상 법령 조각 10개를 잘못 뺐다).
    """
    for line in text.split("\n"):
        line = line.strip()
        if line and any(line in q for q in quarantined) and not any(line in a for a in allowed):
            return True
    return False


def usable(document_id: str, content_sha256: str | None = None, *, url: str | None = None, license: str | None = None) -> bool:
    """새 색인·검색·답변에 쓸 수 있는 문서인지. 수동 확인 대기 문서는 지금 저장된 버전을 사람이 확인했을 때만 쓴다.
    url·license를 주면 확인 기록과도 맞춘다(저장된 이용허락 유형이 확인한 유형과 다르면 쓰지 않는다)."""
    if document_id in HELD:
        return False
    if document_id in LICENSE_PENDING:
        review = LICENSE_REVIEWS.get(document_id)
        if review is None or not review_matches(document_id, url if url is not None else review.url, content_sha256):
            return False
        return license is None or _stored_type(license) == review.license_type
    return True
