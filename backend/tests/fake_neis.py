"""NEIS schoolInfo 합성 응답(공식 샘플 응답의 구조·항목 이름만 따른다). 학교명·주소·전화는 모두 가짜 값이다."""
import json

from pydantic import SecretStr

from app.collectors.neis import NeisClient

KEY = "synthetic-neis-key-DO-NOT-USE-0123456789"


def school(i: int, *, kind: str = "초등학교", district: str = "해운대구", **overrides) -> dict:
    row = {
        "ATPT_OFCDC_SC_CODE": "C10", "ATPT_OFCDC_SC_NM": "부산광역시교육청", "SD_SCHUL_CODE": f"{7150000 + i}",
        "SCHUL_NM": f"합성{i}{kind}", "ENG_SCHUL_NM": f"Synthetic {i} School", "SCHUL_KND_SC_NM": kind, "LCTN_SC_NM": "부산광역시",
        "JU_ORG_NM": "부산광역시합성교육지원청", "FOND_SC_NM": "공립", "ORG_RDNZC": "48000 ", "ORG_RDNMA": f"부산광역시 {district} 합성로 {i} ",
        "ORG_RDNDA": f"(합성동) ", "ORG_TELNO": "000-000-0000", "HMPG_ADRES": f"http://synthetic{i}.example.kr", "COEDU_SC_NM": "남여공학",
        "ORG_FAXNO": None, "HS_SC_NM": None, "INDST_SPECL_CCCCL_EXST_YN": "N", "HS_GNRL_BUSNS_SC_NM": None, "SPCLY_PURPS_HS_ORD_NM": None,
        "ENE_BFE_SEHF_SC_NM": "전기", "DGHT_SC_NM": "주간", "FOND_YMD": "19900301", "FOAS_MEMRD": "19900301", "LOAD_DTM": "20261020",
    }
    row.update(overrides)
    return row


def page_body(rows: list[dict], total: int, code: str = "INFO-000") -> dict:
    return {"schoolInfo": [
        {"head": [{"list_total_count": total}, {"RESULT": {"CODE": code, "MESSAGE": "합성 메시지"}}]},
        {"row": rows},
    ]}


def error_body(code: str) -> dict:
    return {"RESULT": {"CODE": code, "MESSAGE": "합성 오류"}}


class FakeNeis(NeisClient):
    """_get만 바꾼 클라이언트. pages[i]는 pIndex=i+1의 응답(dict·bytes·예외)."""

    def __init__(self, pages: list, *, page_size: int = 100, **kwargs):
        super().__init__(SecretStr(KEY), page_size=page_size, sleep=lambda _s: None, **kwargs)
        self.pages = pages
        self.calls: list[tuple[str, dict, int]] = []

    def _get(self, service: str, filters: dict[str, str], page: int) -> bytes:
        self.calls.append((service, dict(filters), page))
        item = self.pages[min(page - 1, len(self.pages) - 1)] if self.pages else error_body("INFO-200")
        if isinstance(item, list):  # 같은 쪽을 다시 요청하면 차례로 꺼낸다(재시도 확인용).
            item = item.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item if isinstance(item, bytes) else json.dumps(item, ensure_ascii=False).encode("utf-8")


def paged(rows: list[dict], page_size: int, total: int | None = None) -> list[dict]:
    total = len(rows) if total is None else total
    return [page_body(rows[i:i + page_size], total) for i in range(0, max(len(rows), 1), page_size)]
