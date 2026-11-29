"""로컬 OCR·사진 비식별화·로컬 분석·VLM 어댑터(FR-012~014, AI-REQ-02~04, NFR-003).

실제 로컬 OCR 모델(.local/models/ocr)이 있으면 팀 제작 합성 안내문(eval/notice_images.py로 그림, 개인정보 없음, 번호는 가상 값)으로
시험한다. 모델·한글 글꼴이 없으면 해당 시험은 건너뛴다. 외부 VLM·Groq는 부르지 않는다(합성 제공자·가짜 전송만).
"""
import io
import json
import threading
import time

import httpx
import pytest
from pydantic import SecretStr

from app.ai import AIError, GroqProvider
from app.cancel import CallScope
from app.image_input import ImageRejected, ValidatedImage
from app.main import create_app
from app.ocr import LocalOcr, OcrLine, OcrUnavailable, classify_local, decode, item_from_query, needs_redaction, notice_from_lines, redact
from app.privacy import has_sensitive
from app.vision import OcrRedactor, OutboundImage, RedactionUnavailable
from app.vision_provider import GroqVisionProvider
from eval.notice_images import deadline_ok, font_path, parse_deadline, render
from tests.conftest import make_settings
from tests.images import multipart
from tests.session_client import SessionTestClient
from tests.test_image_api import Rules, SyntheticVLM, zone

FAKE_PHONE, FAKE_RRN, FAKE_ACCOUNT = "010-1234-5678", "900101-1234567", "110-123-456789"  # 가상 값
OCR_DIR = ".local/models/ocr"
REAL = LocalOcr(OCR_DIR)
needs_real = pytest.mark.skipif(not REAL.available or font_path() is None, reason="로컬 OCR 모델 또는 한글 글꼴 없음")

NOTICE_ITEM = {"size": 28, "bg": "#ffffff", "lines": [
    "가정통신문: 현장체험학습 안내", "신청 기한: 2026년 12월 5일(금)까지", "준비물: 도시락, 물, 우산",
    f"보호자 연락처 {FAKE_PHONE}", f"주민등록번호 {FAKE_RRN}", f"환불 계좌 {FAKE_ACCOUNT}",
]}


def png_bytes(item=NOTICE_ITEM) -> bytes:
    return render(item)


def validated(data: bytes) -> ValidatedImage:
    from PIL import Image
    with Image.open(io.BytesIO(data)) as opened:
        width, height = opened.size
    return ValidatedImage("png", width, height, False, bytearray(data))


def blank_png(color="#d9c7a0") -> bytes:
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", (320, 240), color).save(out, format="PNG")
    return out.getvalue()


# ── 규칙(모델 없이) ─────────────────────────────────────────

def test_redaction_rule_is_conservative():
    assert needs_redaction(f"문의 {FAKE_PHONE}") and needs_redaction(FAKE_RRN) and needs_redaction(f"계좌 {FAKE_ACCOUNT}")
    assert needs_redaction("연락처 0101 2345")  # 번호 문맥어 + 숫자 4개 이상
    assert needs_redaction("123456789")  # 숫자 9개 이상(OCR이 일부를 잘못 읽어도 가린다)
    assert not needs_redaction("신청 기한: 2026년 12월 5일까지") and not needs_redaction("준비물: 도시락, 물")


def test_notice_rules_copy_text_and_do_not_invent():
    lines = ["겨울방학 방과후학교 신청 안내", "사용 기간 12월 31일까지 사용", "신청 마감: 2026년 12월 18일", "준비물: 신청서, 동의서", "문의 [번호 숨김]"]
    notice = notice_from_lines(lines)
    assert notice["title"] == lines[0] and notice["deadline"] == "2026년 12월 18일"  # '까지'보다 '마감'을 먼저 본다
    assert notice["items"] == ["신청서", "동의서"]
    assert all(point in lines for point in notice["keyPoints"])
    none = notice_from_lines(["학부모 총회 안내", "많은 참석 바랍니다"])
    assert none["deadline"] is None and none["items"] == []  # 원문에 없으면 만들지 않는다
    bullets = notice_from_lines(["서류 제출 안내", "제출 서류", "- 재학증명서", "- 등본", "끝"])
    assert bullets["items"] == ["재학증명서", "등본"]


def test_item_words_never_turn_dangerous_or_bulky_items_into_general_waste():
    assert item_from_query("다 쓴 건전지 어떻게 버려?") == ("건전지", "hazardous")
    assert item_from_query("소파 버리려면") == ("소파", "bulky")
    assert item_from_query("페트병 분리배출") == ("페트병", "recyclable")
    assert item_from_query("이거 어떻게 버려?") == (None, "unknown")
    assert item_from_query(None) == (None, "unknown")
    assert classify_local([], "소파 버리려면") == "waste" and classify_local([], "이거 뭐야") == "unknown"
    assert classify_local(["주민세 납부 안내", "납기: 2026. 12. 15."], None) == "notice"


def test_deadline_judge_reads_the_end_date():
    assert parse_deadline("2026년12월1일~12월12일까지") == (None, 12, 12)
    assert parse_deadline("2027.1.8.(금)까지") == (2027, 1, 8)
    assert deadline_ok("12월 4일(금)까지", [2026, 12, 4]) and not deadline_ok(None, [2026, 12, 4])
    assert not deadline_ok("2025년 12월 4일", [2026, 12, 4])


def test_corrupt_image_is_rejected_not_treated_as_empty():
    data = bytearray(blank_png())
    broken = ValidatedImage("png", 320, 240, False, data[: len(data) // 2])
    with pytest.raises(ImageRejected) as caught:
        decode(broken)
    assert caught.value.code == "IMAGE_CORRUPT"
    wrong_size = ValidatedImage("png", 999, 240, False, bytearray(blank_png()))
    with pytest.raises(ImageRejected):
        decode(wrong_size)


class FakeOcr:
    """로컬 OCR 흉내(모델 없이). read가 정해 둔 줄을 돌려주고, hold가 있으면 풀릴 때까지 기다린다."""

    def __init__(self, lines, available=True, fail=False):
        self.lines, self._available, self.fail = lines, available, fail
        self.entered, self.release, self.calls = threading.Event(), threading.Event(), 0
        self.release.set()

    @property
    def available(self):
        return self._available

    def read(self, rgb):
        self.calls += 1
        self.entered.set()
        self.release.wait(5)
        if self.fail:
            raise OcrUnavailable()
        return [OcrLine(text, score, (0, 0, 10, 10)) for text, score in self.lines]


def client(ocr, **settings):
    values = {"image_analysis_enabled": True, "image_local_ocr_enabled": True} | settings
    app = create_app(make_settings(**values), local_ocr=ocr)
    return SessionTestClient(app)


def send(c, data, query="안내문 기한 알려줘", district=None):
    fields = [("image", "upload.png", "image/png", data)]
    if query is not None:
        fields.append(("query", None, None, query.encode()))
    if district is not None:
        fields.append(("district", None, None, district.encode()))
    body, ctype = multipart(fields)
    return c.post("/api/chat/image", content=body, headers={"Content-Type": ctype})


def test_local_path_masks_numbers_and_skips_low_confidence_lines():
    ocr = FakeOcr([("수도요금 납부 안내", 0.99), ("납부기한 2026-11-30", 0.98), (f"문의 {FAKE_PHONE}", 0.97), ("납기 2099-01-01", 0.4)])
    with client(ocr) as c:
        r = send(c, blank_png())
    body = r.json()
    assert r.status_code == 200 and body["analysisMode"] == "local" and body["imageType"] == "notice"
    assert body["notice"]["deadline"] == "2026-11-30"  # 신뢰도 낮은 줄(2099)은 쓰지 않는다
    assert FAKE_PHONE not in r.text and body["masked"] is True


def test_local_ocr_failure_is_not_treated_as_no_personal_data():
    with client(FakeOcr([], fail=True)) as c:
        r = send(c, blank_png())
    assert r.status_code == 503 and r.json()["code"] == "IMAGE_ANALYSIS_UNAVAILABLE"


def test_local_path_off_keeps_the_existing_block():
    with client(FakeOcr([("안내", 0.99)]), image_local_ocr_enabled=False) as c:
        assert send(c, blank_png()).json()["code"] == "IMAGE_ANALYSIS_UNAVAILABLE"
    with client(FakeOcr([("안내", 0.99)]), image_analysis_enabled=False) as c:
        assert send(c, blank_png()).json()["code"] == "IMAGE_ANALYSIS_UNAVAILABLE"
    with client(FakeOcr([("안내", 0.99)], available=False)) as c:
        assert send(c, blank_png()).json()["code"] == "IMAGE_ANALYSIS_UNAVAILABLE"


def test_local_waste_uses_question_item_and_real_rule_shape():
    rules = Rules([zone(waste_type="general")])
    app = create_app(make_settings(image_analysis_enabled=True, image_local_ocr_enabled=True), local_ocr=FakeOcr([]), waste_rules=rules)
    with SessionTestClient(app) as c:
        sofa = send(c, blank_png(), query="소파 버리려면 어떻게 해?", district="해운대구").json()
        cell = send(c, blank_png(), query="건전지 버리는 법", district="해운대구").json()
        unknown = send(c, blank_png(), query="이거 뭐야?", district="해운대구").json()
        ask = send(c, blank_png(), query="소파 버리려면", district=None).json()
    assert sofa["imageType"] == "waste" and sofa["analysisMode"] == "local" and sofa["waste"]["status"] == "unclassifiable"
    assert cell["waste"]["status"] == "unclassifiable"  # 위험 물품을 생활쓰레기로 안내하지 않는다
    assert unknown["noEvidence"] is True and unknown["analysisMode"] == "local"
    assert ask["needsDistrict"] is True


def test_reset_during_local_ocr_returns_no_result():
    ocr = FakeOcr([("안내", 0.99), ("신청 기한: 12월 5일까지", 0.99)])
    ocr.release.clear()
    app = create_app(make_settings(image_analysis_enabled=True, image_local_ocr_enabled=True), local_ocr=ocr)
    with SessionTestClient(app) as c:
        c.post("/api/session")
        box = {}
        thread = threading.Thread(target=lambda: box.setdefault("r", send(c, blank_png())))
        thread.start()
        assert ocr.entered.wait(5)
        conversation = "SyntheticTestConversation"
        assert c.post("/api/chat/conversation/reset", json={"conversationId": conversation}).status_code == 204
        thread.join(5)
        ocr.release.set()
    assert box["r"].status_code == 409  # 초기화 뒤 늦은 결과를 보이지 않는다


def test_production_never_sends_images_out_but_local_reading_is_allowed():
    vlm = SyntheticVLM()
    app = create_app(make_settings(app_env="production", session_cookie_secure=True, image_analysis_enabled=True, image_local_ocr_enabled=True,
                                   image_external_approved=True), local_ocr=FakeOcr([("주민세 납부 안내", 0.99), ("납기: 2026. 12. 15.", 0.99)]),
                     image_provider=vlm)
    assert app.state.image.blocked_reason() == "production_disabled"
    with SessionTestClient(app) as c:
        r = send(c, blank_png())
    assert r.json()["analysisMode"] == "local" and vlm.calls == []


# ── 실제 로컬 OCR(합성 안내문) ─────────────────────────────────

@needs_real
def test_real_ocr_redacts_numbers_in_a_separate_copy():
    data = png_bytes()
    image = validated(data)
    result = redact(image, REAL, min_confidence=0.8)
    assert result.regions >= 3 and bytes(image.sanitized) == data  # 원본은 그대로, 칠한 것은 별도 사본
    again = REAL.read(decode(ValidatedImage("jpeg", result.width, result.height, False, result.data)))
    text = " ".join(line.text for line in again)
    assert "2026" in text and "도시락" in text  # 기한·준비물은 남는다
    assert not any(has_sensitive(line.text) for line in again) and "1234567" not in text.replace("-", "")
    assert all(FAKE_PHONE not in line for line in result.lines)


@needs_real
def test_real_ocr_blocks_when_confidence_is_uncertain():
    redactor = OcrRedactor(REAL, approved=True, min_confidence=1.0001)
    with pytest.raises(RedactionUnavailable):
        redactor.redact(validated(png_bytes()), time.monotonic() + 30)
    assert not OcrRedactor(REAL, approved=False, min_confidence=0.8).reliable  # B 승인 없이는 외부 전송용으로 믿지 않는다


@needs_real
def test_real_local_notice_through_api():
    app = create_app(make_settings(image_analysis_enabled=True, image_local_ocr_enabled=True), local_ocr=REAL)
    with SessionTestClient(app) as c:
        r = send(c, png_bytes())
    body = r.json()
    assert r.status_code == 200 and body["analysisMode"] == "local" and body["imageType"] == "notice"
    assert deadline_ok(body["notice"]["deadline"], [2026, 12, 5]) and "도시락" in body["notice"]["items"]
    assert body["masked"] is True and FAKE_PHONE not in r.text and FAKE_RRN not in r.text and FAKE_ACCOUNT not in r.text


@needs_real
def test_external_path_sends_only_the_redacted_copy():
    vlm = SyntheticVLM({"imageType": "notice", "readable": True, "waste": None, "notice": {
        "title": "가정통신문: 현장체험학습 안내", "keyPoints": [], "deadline": "2026년 12월 5일(금)까지", "items": ["도시락"]}})
    from app.vision import image_digest
    allowed = frozenset({image_digest(validated(png_bytes()))})
    redactor = OcrRedactor(REAL, approved=True, min_confidence=0.8, allowlist=allowed)
    app = create_app(make_settings(image_analysis_enabled=True, image_local_ocr_enabled=True, image_external_approved=True),
                     image_provider=vlm, image_redactor=redactor, local_ocr=REAL)
    with SessionTestClient(app) as c:
        other = send(c, render({**NOTICE_ITEM, "lines": NOTICE_ITEM["lines"][:3] + ["합성 다른 사진"]}))
        r = send(c, png_bytes())
    # 허용 목록에 없는 사진(일반 사용자 사진과 같음)은 승인 상태에서도 외부로 보내지 않고 로컬로만 읽는다.
    assert other.status_code == 200 and other.json()["analysisMode"] == "local"
    assert r.status_code == 200 and r.json()["analysisMode"] == "vlm"
    [(payload, image)] = vlm.calls
    assert isinstance(image, OutboundImage) and image.format == "jpeg" and image.redacted_regions >= 3
    assert not any(image.data)  # 보낸 뒤 이 코드의 사본은 0으로 덮어쓴다


# ── VLM 어댑터(실제 호출 없음) ─────────────────────────────────

def test_vision_body_shape_and_sensitive_question_block():
    groq = GroqProvider(SecretStr("synthetic-not-a-key"), base_url="https://ai.test/v1", transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    provider = GroqVisionProvider(groq, model="qwen/qwen3.8-27b", reasoning_effort="none", zero_retention_confirmed=False)
    image = OutboundImage("jpeg", 2, 2, bytearray(b"\xff\xd8synthetic"), 0)
    body = provider.body(prompt="p", payload={"question": "기한"}, image=image, schema={"type": "object"})
    content = body["messages"][1]["content"]
    assert content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,") and body["response_format"]["json_schema"]["strict"] is True
    assert body["reasoning_effort"] == "none" and body["reasoning_format"] == "hidden" and body["model"] == "qwen/qwen3.8-27b"
    masked = provider.body(prompt="p", payload={"question": f"문의 {FAKE_PHONE}"}, image=image, schema={})
    assert FAKE_PHONE not in json.dumps(masked["messages"][1]["content"][0], ensure_ascii=False)
    assert provider.zero_retention_confirmed is False


def test_vision_call_goes_through_the_shared_provider_and_quota():
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": json.dumps({"ok": True})}}], "usage": {}})

    class Quota:
        calls = 0

        def acquire(self):
            Quota.calls += 1

    groq = GroqProvider(SecretStr("synthetic-not-a-key"), base_url="https://ai.test/v1", transport=httpx.MockTransport(handler), quota=Quota())
    provider = GroqVisionProvider(groq, model="qwen/qwen3.8-27b", reasoning_effort="none", zero_retention_confirmed=True)
    scope = CallScope(time.monotonic() + 15)
    out = provider.analyze(prompt="p", payload={"question": None}, image=OutboundImage("jpeg", 1, 1, bytearray(b"x"), 0), schema={}, timeout=15, scope=scope)
    assert out == {"ok": True} and Quota.calls == 1 and seen[0]["model"] == "qwen/qwen3.8-27b"
    cancelled = CallScope(time.monotonic() + 15)
    cancelled.cancel("cancelled", wait=False)
    with pytest.raises((AIError, Exception)):
        provider.analyze(prompt="p", payload={}, image=OutboundImage("jpeg", 1, 1, bytearray(b"x"), 0), schema={}, timeout=15, scope=cancelled)
    assert len(seen) == 1  # 취소된 요청은 보내지 않는다


def test_create_app_builds_real_vision_provider_only_with_approval():
    plain = create_app(make_settings(groq_api_key="synthetic-not-a-key", image_analysis_enabled=True))
    assert plain.state.image.blocked_reason() == "no_local_redaction"
    approved = create_app(make_settings(groq_api_key="synthetic-not-a-key", image_analysis_enabled=True, image_external_approved=True,
                                        ocr_model_dir=OCR_DIR))
    assert approved.state.image.blocked_reason() == "no_local_redaction"  # 허용 목록이 없으면 승인 표시만으로 외부 전송 불가
    import tempfile
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
        f.write("0" * 64 + chr(10))
    listed = create_app(make_settings(groq_api_key="synthetic-not-a-key", image_analysis_enabled=True, image_external_approved=True,
                                      ocr_model_dir=OCR_DIR, image_external_allowlist=f.name))
    expected = "retention_unconfirmed" if REAL.available else "no_local_redaction"
    assert listed.state.image.blocked_reason() == expected  # ZDR 확인 전에는 보내지 않는다
