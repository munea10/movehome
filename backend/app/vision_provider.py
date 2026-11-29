"""사진(VLM) 제공자 어댑터(COMP-12 AIService의 이미지 부분, NFR-005). 기본 모델 qwen/qwen3.8-27b(Groq, Preview).

- 한 번만 보낸다. 재시도(최대 1회)·15초 제한·전체 마감은 ImageAnalyzer(app/vision.py)가 정한다.
- 실제 전송은 GroqProvider._call을 그대로 쓴다: 공통 일일 호출 상한(재시도 포함), 실제 첫 쓰기 직전의 취소·마감 확인(H7),
  리다이렉트 금지, 인증키 비출력, 429 retry-after, 4xx 재시도 금지가 텍스트 호출과 같다.
- 보내는 것은 로컬 비식별화를 거친 사본(OutboundImage)과 마스킹한 질문뿐이다. 보내기 직전 질문을 다시 검사한다.
- Groq 공식 문서(2026-11-29): 사진 입력 지원 모델은 qwen/qwen3.8-27b(Preview)와 meta-models/muse-spark-open(제한 Preview),
  요청 최대 20MB·사진 3장, JSON 모드·json_schema(strict) 지원. Preview 모델의 데이터 처리 조건은 운영 모델과 같다고 가정하지 않는다.
"""
import base64
import json

from app.ai import AIError, GroqProvider, outbound_has_sensitive, reasoning_params
from app.cancel import CallScope
from app.privacy import mask_tree

MAX_COMPLETION_TOKENS = 800
MAX_REQUEST_BYTES = 19 * 1024 * 1024  # 공식 한도 20MB보다 조금 작게


class GroqVisionProvider:
    def __init__(self, groq: GroqProvider, *, model: str, reasoning_effort: str | None, zero_retention_confirmed: bool,
                 response_format: str = "json_schema"):
        self._groq = groq
        self._model = model
        self._effort = reasoning_effort
        self.zero_retention_confirmed = zero_retention_confirmed
        self._format = response_format

    def __repr__(self) -> str:
        return f"GroqVisionProvider(model={self._model!r})"

    def body(self, *, prompt: str, payload: dict, image, schema: dict) -> dict:
        text = json.dumps(mask_tree(payload), ensure_ascii=False)
        if outbound_has_sensitive([{"content": text}]):
            raise AIError("blocked")
        mime = "image/png" if image.format == "png" else "image/jpeg"
        encoded = base64.b64encode(bytes(image.data)).decode("ascii")
        if len(encoded) + len(text) + len(prompt) > MAX_REQUEST_BYTES:
            raise AIError("blocked")
        if self._format == "json_schema":
            response_format = {"type": "json_schema", "json_schema": {"name": "image", "strict": True, "schema": schema}}
        else:
            response_format = {"type": "json_object"}
        return {
            "model": self._model, "temperature": 0, "max_completion_tokens": MAX_COMPLETION_TOKENS, "response_format": response_format,
            "messages": [
                {"role": "system", "content": prompt},
                {"role": "user", "content": [{"type": "text", "text": text}, {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}}]},
            ],
        } | reasoning_params(self._model, self._effort)

    def analyze(self, *, prompt: str, payload: dict, image, schema: dict, timeout: float, scope: CallScope) -> dict:
        body = self.body(prompt=prompt, payload=payload, image=image, schema=schema)
        try:
            return self._groq._call("image", body, scope.deadline, scope)
        finally:
            body.clear()
