"""답변 피드백(FR-019). 사용자와 연결되지 않는 답변별 불투명 ID만 쓴다.

- 답변 ID = 'msg_' + 답변 종류 1글자 + 무작위 96비트 + 서명 64비트(HMAC-SHA256, 서버 키). 사용자·세션·질문·시각을 담지 않는다.
- 서버가 만든 ID만 피드백을 받는다(임의 ID로 집계를 부풀리지 못하게). 답변 종류는 집계용이며 서명으로 바꾸지 못한다.
- 키가 설정되지 않으면 프로세스마다 새 키를 만든다: 재시작·다른 워커가 준 ID의 피드백은 받지 않는다(안전한 쪽).
"""
import hashlib
import hmac
import re
import secrets

KINDS = {"settlement": "s", "neighborhood": "n", "benefit": "b", "school": "c", "other": "o", "image": "i"}
_BY_CODE = {code: kind for kind, code in KINDS.items()}
_ID = re.compile(r"^msg_([snbcoi])([0-9a-f]{24})([0-9a-f]{16})$")


class FeedbackSigner:
    def __init__(self, key: bytes | None = None):
        self._key = key or secrets.token_bytes(32)

    def _sign(self, code: str, nonce: str) -> str:
        return hmac.new(self._key, f"feedback|{code}|{nonce}".encode(), hashlib.sha256).hexdigest()[:16]

    def issue(self, kind: str) -> str:
        code = KINDS.get(kind, "o")
        nonce = secrets.token_hex(12)
        return f"msg_{code}{nonce}{self._sign(code, nonce)}"

    def kind_of(self, message_id: str) -> str | None:
        """서버가 만든 ID이면 답변 종류, 아니면 None."""
        match = _ID.fullmatch(message_id or "")
        if not match or not hmac.compare_digest(match[3], self._sign(match[1], match[2])):
            return None
        return _BY_CODE[match[1]]
