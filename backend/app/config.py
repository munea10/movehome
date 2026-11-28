"""환경변수 기반 설정(NFR-007). 비밀 값은 코드·저장소에 두지 않고 .env 또는 실행 환경에서만 읽는다."""
from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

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

    # 브라우저 출처. 쿠키를 쓰므로 정확한 출처만 허용한다(와일드카드 금지).
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    # 익명 세션(FR-005·006, NFR-003)
    session_idle_minutes: int = Field(30, ge=1, le=24 * 60)
    # 쿠키 이름의 앞부분. 실제 이름은 세션마다 다르다(routes/session.py).
    session_cookie_name: str = "mh_sid"
    session_cookie_secure: bool = False
    session_sweep_interval_s: int = Field(60, ge=1, le=3600)
    session_max_count: int = Field(10_000, ge=10)

    @field_validator("data_go_kr_service_key", "neis_api_key", "kakao_rest_api_key")
    @classmethod
    def _blank_key(cls, value: SecretStr | None) -> SecretStr | None:
        return value if value and value.get_secret_value().strip() else None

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
        if self.db_pool_min > self.db_pool_max:
            raise ValueError("DB_POOL_MIN은 DB_POOL_MAX 이하여야 합니다.")
        return self

    @property
    def allowed_origins(self) -> list[str]:
        return [o.strip().rstrip("/") for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
