"""환경변수 기반 설정(NFR-007). 비밀 값은 코드·저장소에 두지 않고 .env 또는 실행 환경에서만 읽는다."""
import os
from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # MOVEHOME_ENV_FILE로 읽을 env 파일을 바꿀 수 있다(시연: .env.demo). 지정하지 않으면 기존처럼 .env만 읽는다.
    model_config = SettingsConfigDict(env_file=os.environ.get("MOVEHOME_ENV_FILE", ".env"), env_file_encoding="utf-8", extra="ignore")

    app_env: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"

    # PostgreSQL(COMP-13). 비밀번호가 들어가므로 SecretStr로 두고 로그·오류에 출력하지 않는다.
    database_url: SecretStr | None = None
    db_pool_min: int = Field(1, ge=0, le=20)
    db_pool_max: int = Field(5, ge=1, le=50)
    db_connect_timeout_s: int = Field(3, ge=1, le=30)

    # ChromaDB(COMP-14). CHROMA_HOST가 있으면 HTTP 서버, 없고 CHROMA_PERSIST_DIR가 있으면 내장 영속 모드, 둘 다 없으면 미사용.
    chroma_host: str | None = None
    chroma_port: int = 8001
    chroma_persist_dir: str | None = None
    chroma_collection: str = "movehome_documents"

    # AI(COMP-12). 제공자·모델은 설정으로 바꾼다. 키는 로그·오류·응답에 출력하지 않는다.
    groq_api_key: SecretStr | None = None
    ai_base_url: str = "https://api.groq.com/openai/v1"
    # 텍스트(의도 분류·인용 단위 선택)와 사진(VLM)을 따로 설정한다. 기본값은 Groq 공식 문서 기준 후보이며 팀 확정 전이다.
    # openai/gpt-oss-20b: 엄격한 json_schema 지원. qwen/qwen3.8-27b: 사진 입력 지원, Groq에서 Preview(운영 비권장·DPA의 Beta 제외 조항 확인 필요).
    ai_text_model: str = "openai/gpt-oss-20b"
    ai_intent_model: str = "openai/gpt-oss-20b"
    ai_vision_model: str = "qwen/qwen3.8-27b"
    # 모델이 지원하는 추론 설정(app/ai.reasoning_params가 모델별로 바꾼다). 빈 값이면 보내지 않는다.
    ai_reasoning_effort: str | None = "low"
    ai_vision_reasoning_effort: str | None = "none"
    # Groq 콘솔의 Zero Data Retention을 켠 것을 사람이 확인했을 때만 true. 운영에서는 true가 아니면 AI 상담을 열지 않는다.
    ai_zero_retention_confirmed: bool = False
    # AI 제공자가 없을 때 상담 의도를 낱말 규칙으로 나눈다(내부 시연 전용, 운영에서는 무시). 정착 상담은 여전히 AI가 필요하다.
    chat_rule_intents: bool = False
    # 로컬 임베딩 모델 위치(Git 제외)와 검색 기준
    embedding_dir: str = ".local/models"
    rag_top_k: int = Field(4, ge=1, le=8)
    rag_min_score: float = Field(0.86, ge=0, le=1)
    # 혜택 근거 검색(FR-010·011, AI-REQ-01·06). 정착 상담 색인과 다른 별도 컬렉션(이름이 movehome_benefits_로 시작)만 쓴다.
    # 비어 있으면 혜택 질문은 기존 정형 조회만 한다. 운영 환경에서는 쓰지 않는다(상담 경로의 결함 C2·H7 미해결).
    benefit_collection: str | None = None
    benefit_min_score: float = Field(0.86, ge=0, le=1)
    # 사진 분석(FR-012~014). 사람이 켜야 하며, 켜도 로컬 비식별화·제공자 ZDR이 확인되지 않으면 외부로 보내지 않는다(app/vision.py).
    image_analysis_enabled: bool = False
    # 로컬 OCR(app/ocr.py). 켜면 외부 전송이 막힌 동안 사진을 이 컴퓨터 안에서만 읽는다(안내문 항목 추출·질문 글의 물품 이름).
    image_local_ocr_enabled: bool = False
    ocr_model_dir: str = ".local/models/ocr"
    ocr_min_confidence: float = Field(0.8, ge=0.5, le=1)  # 외부 전송 전: 이보다 낮은 줄이 하나라도 있으면 보내지 않는다
    ocr_local_min_confidence: float = Field(0.7, ge=0.3, le=1)  # 로컬 결과: 이보다 낮은 줄은 결과에 쓰지 않는다
    # 사진 외부(VLM) 전송 승인. 로컬 OCR은 얼굴·서명·이름·주소를 찾지 못하므로 팀 제작 합성 이미지만 쓰는 검증 환경에서 B가 켠다.
    image_external_approved: bool = False
    # 외부 전송을 허용할 사진의 SHA-256 목록 파일(평가용 합성 이미지만, 한 줄에 하나). 없거나 비면 외부로 보내지 않는다.
    image_external_allowlist: str | None = None
    ai_vision_response_format: Literal["json_schema", "json_object"] = "json_schema"
    ai_text_response_format: Literal["json_schema", "json_object"] = "json_schema"

    # 관리자(NFR-007, FR-018). 기본 비활성. 켜도 CLI(create-admin)로 만든 활성 계정이 없으면 비활성으로 본다. 기본 계정·비밀번호 없음.
    admin_enabled: bool = False
    admin_session_idle_minutes: int = Field(30, ge=5, le=240)
    admin_session_max_hours: int = Field(8, ge=1, le=24)
    admin_max_failed_attempts: int = Field(5, ge=3, le=20)
    admin_lock_minutes: int = Field(15, ge=1, le=24 * 60)
    # 모든 아이디를 합친 로그인 실패 한도(10분). 넘으면 잠시 모든 로그인을 거절한다.
    admin_global_failure_limit: int = Field(50, ge=5, le=10_000)

    # 예약 수집(FR-018). 기본 비활성. 요일·시각·학기 날짜는 팀 합의 전 임시 정책(한국 시간).
    scheduler_enabled: bool = False
    scheduler_tick_s: int = Field(60, ge=10, le=3600)
    scheduler_catchup_hours: int = Field(24, ge=1, le=24 * 7)
    schedule_benefits: str = "mon 04:00"  # DATA-01 주 1회
    schedule_rent: str = "2 05:00"  # DATA-02 월 1회(매월 2일)
    schedule_schools: str = "03-10,09-10 03:00"  # DATA-05 학기별 1회

    # 답변 ID 서명 키(FR-019). 비우면 프로세스마다 새로 만든다(재시작·다른 워커의 답변 ID는 피드백을 받지 않음).
    feedback_signing_key: SecretStr | None = None

    # 공공데이터포털 일반 인증키(DATA-01 등 수집). 수집 명령에서만 쓰며 로그·오류·응답에 출력하지 않는다.
    data_go_kr_service_key: SecretStr | None = None
    # NEIS 교육정보 개방 포털 인증키(DATA-05 수집). 없으면 샘플 5건만 나오므로 수집하지 않는다.
    neis_api_key: SecretStr | None = None

    # 카카오 로컬 REST API(DATA-06, COMP-10 MapService). 서버에서만 쓰며 프론트(VITE_)에 넣지 않는다.
    # KAKAO_LOCAL_ENABLED=true일 때만 실제로 호출한다(무료 쿼터는 첫 번째로 활성화한 앱에만 있고 초과분은 유료).
    kakao_rest_api_key: SecretStr | None = None
    kakao_local_enabled: bool = False
    # 이 서버가 하루(KST)에 보내는 로컬 API 요청 상한(재시도 포함). 공식 무료 일일 쿼터(API별 100,000건)보다 훨씬 낮게 둔다.
    kakao_daily_call_limit: int = Field(1000, ge=0, le=100_000)
    # 같은 요청 결과를 서버 메모리에만 두는 시간. 원본 요구사항 NFR-009의 24시간을 넘을 수 없다. DB·파일에는 저장하지 않는다.
    kakao_cache_ttl_s: int = Field(24 * 60 * 60, ge=0, le=24 * 60 * 60)
    kakao_cache_max_entries: int = Field(1000, ge=0, le=100_000)
    kakao_timeout_s: float = Field(15, gt=0, le=15)
    # Groq 일일 호출 상한(한국 날짜, 재시도 포함, 여러 워커 공통 PostgreSQL 카운터). 무료 플랜 하루 1,000회보다 낮게 둔다.
    groq_daily_call_limit: int = Field(900, ge=0, le=100_000)
    # 내부 개발·검증용 전월세 CSV(DATA-02-CSV) 통계를 동네 추천에 쓸지. APP_ENV=development에서만 효과가 있고 운영에서는 켤 수 없다.
    rent_csv_internal_enabled: bool = False

    # 브라우저 출처. 쿠키를 쓰므로 정확한 출처만 허용한다(와일드카드 금지).
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    # 익명 세션(FR-005·006, NFR-003)
    session_idle_minutes: int = Field(30, ge=1, le=24 * 60)
    # 쿠키 이름의 앞부분. 실제 이름은 세션마다 다르다(routes/session.py).
    session_cookie_name: str = "mh_sid"
    session_cookie_secure: bool = False
    session_sweep_interval_s: int = Field(60, ge=1, le=3600)
    session_max_count: int = Field(10_000, ge=10)

    @field_validator("data_go_kr_service_key", "groq_api_key", "feedback_signing_key", "neis_api_key", "kakao_rest_api_key")
    @classmethod
    def _blank_key(cls, value: SecretStr | None) -> SecretStr | None:
        return value if value and value.get_secret_value().strip() else None

    @field_validator("ai_reasoning_effort", "ai_vision_reasoning_effort")
    @classmethod
    def _blank_effort(cls, value: str | None) -> str | None:
        return value.strip() or None if value else None

    @field_validator("cors_origins")
    @classmethod
    def _no_wildcard(cls, value: str) -> str:
        if "*" in value:
            raise ValueError("CORS_ORIGINS에 와일드카드를 쓸 수 없습니다(자격 증명 쿠키 사용).")
        return value

    @model_validator(mode="after")
    def _production_rules(self) -> "Settings":
        if self.app_env == "production" and not self.session_cookie_secure:
            raise ValueError("운영 환경에서는 SESSION_COOKIE_SECURE=true가 필요합니다.")
        if self.app_env == "production" and self.rent_csv_internal_enabled:
            raise ValueError("운영 환경에서는 RENT_CSV_INTERNAL_ENABLED를 켤 수 없습니다(내부 검증용 자료).")
        if self.db_pool_min > self.db_pool_max:
            raise ValueError("DB_POOL_MIN은 DB_POOL_MAX 이하여야 합니다.")
        return self

    @property
    def ai_enabled(self) -> bool:
        return self.groq_api_key is not None and (self.app_env != "production" or self.ai_zero_retention_confirmed)

    @property
    def allowed_origins(self) -> list[str]:
        return [o.strip().rstrip("/") for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
