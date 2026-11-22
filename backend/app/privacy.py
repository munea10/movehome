"""개인정보 마스킹(AI-REQ-03 보조). 프론트 lib/chat-privacy.ts와 같은 규칙.

정의한 형식의 주민번호·전화번호와 문맥으로 확인 가능한 계좌번호만 가린다. 주소·날짜·금액 숫자는 그대로 둔다.
LLM 전송 전·출력 후 마스킹 전체는 AI 연동 단계에서 검증한다.
"""
import re

_RESIDENT = re.compile(r"(?<!\d)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])[- ]?[1-8]\d{6}(?!\d)")
_PHONE = re.compile(r"(?<!\d)(?:01[016789]|02|0[3-6][1-5]|070|050[2-8])[- ]?\d{3,4}[- ]?\d{4}(?!\d)")
_ACCOUNT = re.compile(r"((?:은행\s*)?계좌(?:\s*번호)?\s*(?:[:：=]|는|은)?\s*)(\d(?:-?\d){9,15})(?!-?\d)")
HIDDEN = "[번호 숨김]"


def mask_sensitive(text: str) -> str:
    text = _ACCOUNT.sub(lambda m: m.group(1) + HIDDEN, text)
    text = _RESIDENT.sub(HIDDEN, text)
    return _PHONE.sub(HIDDEN, text)
