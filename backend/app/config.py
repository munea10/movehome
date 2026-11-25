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

    # 브라우저 출처. 쿠키를 쓰므로 정확한 출처만 허용한다(와일드카드 금지).
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    # 익명 세션(FR-005·006, NFR-003)
    session_idle_minutes: int = Field(30, ge=1, le=24 * 60)
    # 쿠키 이름의 앞부분. 실제 이름은 세션마다 다르다(routes/session.py).
    session_cookie_name: str = "mh_sid"
    session_cookie_secure: bool = False
    session_sweep_interval_s: int = Field(60, ge=1, le=3600)
    session_max_count: int = Field(10_000, ge=10)

    @field_validator("data_go_kr_service_key")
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
