"""FastAPI 애플리케이션(COMP-02 Backend API).

실행: uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000 --workers 1
세션을 프로세스 메모리에 두므로 워커는 1개만 쓴다(app/sessions.py 참고).
"""
import asyncio
import contextlib
import logging
import threading
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from .ai import AIService, GroqProvider, TextProvider
from .chat import ChatService
from .session_generation import GenerationMiddleware
from .config import Settings, get_settings
from .db import Database
from .errors import install_error_handlers
from .middleware import RequestMiddleware, configure_logging
from .routes import admin, benefits, chat, data_sources, feedback, health, image, locations, neighborhoods, pending, schools, session
from .sessions import SessionStore
from .admin_auth import AdminAuth
from .admin_jobs import JobManager
from .feedback import FeedbackSigner
from .map_service import MapService
from .scheduler import Scheduler
from .ocr import LocalOcr
from .vision import ImageAnalyzer, OcrRedactor
from .vector_store import VectorStore, connect_chroma

logger = logging.getLogger("movehome")


class VectorHolder:
    """ChromaDB 연결을 늦게 만들고, 실패하면 다음 확인 때 다시 시도한다(서버가 늦게 떠도 앱은 동작)."""

    def __init__(self, settings: Settings):
        self._settings = settings
        self._store: VectorStore | None = None
        self._client = None
        self._lock = threading.Lock()

    @property
    def configured(self) -> bool:
        return bool(self._settings.chroma_host or self._settings.chroma_persist_dir)

    def get(self) -> VectorStore | None:
        if self._store is not None or not self.configured:
            return self._store
        with self._lock:
            if self._store is None:
                try:
                    client = connect_chroma(host=self._settings.chroma_host, port=self._settings.chroma_port, persist_dir=self._settings.chroma_persist_dir)
                    if client is not None:
                        self._client = client
                        self._store = VectorStore(client, self._settings.chroma_collection)
                except Exception as exc:  # noqa: BLE001 - 클라이언트 모드별 연결 오류
                    logger.warning("vector_connect_failed type=%s", type(exc).__name__)
        return self._store

    def client(self):
        """상담 검색용 클라이언트. 연결할 수 없으면 None."""
        self.get()
        return self._client

    def status(self) -> str:
        if not self.configured:
            return "not_configured"
        store = self.get()
        return "ok" if store is not None and store.ping() else "unavailable"


def touch_session(request: Request) -> None:
    """세션 쿠키가 붙은 API 요청을 마지막 활동으로 기록한다(30분 미사용 기준). 만료된 세션은 여기서 지워진다."""
    tokens = session.session_tokens(request)
    if tokens:
        found = request.app.state.sessions.resolve(tokens, touch=True)
        if found.data is not None:
            request.app.state.sessions.touch_generation(found.data.generation)
        request.state.session_moved = found.moved  # 합친 중복 세션(C2)을 응답 머리글로 알린다


async def _sweep_forever(store: SessionStore, interval_s: int) -> None:
    """가장 먼저 만료될 세션의 만료 시각에 맞춰 깨어나 메모리에서 지운다(B9). 세션이 없거나 멀면 interval_s마다 다시 계산한다.
    만료 시각이 지나면 그 전에도 조회·저장·상담에는 이미 쓸 수 없다(요청 때 즉시 확인)."""
    while True:
        expiry = store.next_expiry()
        wait = interval_s if expiry is None else min(interval_s, max(0.0, expiry - store.now()))
        store.changed.clear()
        await asyncio.sleep(max(wait, 0.01))
        removed = store.sweep()
        if removed:
            logger.info("session_sweep removed=%d", removed)


async def _schedule_forever(scheduler, interval_s: int) -> None:
    """예약 회차를 주기적으로 확인한다. 실패해도 다음 확인을 계속한다(오류 원문은 남기지 않음)."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    while True:
        try:
            await asyncio.to_thread(scheduler.tick, datetime.now(ZoneInfo("Asia/Seoul")))
        except Exception as exc:  # noqa: BLE001
            logger.error("schedule_tick_failed type=%s", type(exc).__name__)
        await asyncio.sleep(interval_s)


def _log_schema(db) -> None:
    """시작할 때 마이그레이션 적용 상태를 남긴다(값·버전만). 최신이 아니면 해당 기능은 SCHEMA_OUTDATED로 안내된다."""
    if not db.configured:
        return
    from .db.migrate import schema_status
    try:
        with db.connection() as conn:
            state = schema_status(conn)
    except Exception as exc:  # noqa: BLE001
        logger.warning("schema_check_failed type=%s", type(exc).__name__)
        return
    if state["status"] != "ok":
        logger.warning("schema_not_ready status=%s applied=%s expected=%s", state["status"], state["applied"], state["expected"])


def create_app(settings: Settings | None = None, *, database: Database | None = None, sessions: SessionStore | None = None,
               ai_provider: TextProvider | None = None, embedder=None, image_provider=None, image_redactor=None,
               waste_rules=None, job_runners=None, job_blocked=None, local_ocr=None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)
    db = database or Database(
        settings.database_url.get_secret_value() if settings.database_url else None,
        min_size=settings.db_pool_min, max_size=settings.db_pool_max, connect_timeout_s=settings.db_connect_timeout_s,
    )
    store = sessions or SessionStore(settings.session_idle_minutes * 60, max_sessions=settings.session_max_count)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        from multiprocessing import parent_process

        # Uvicorn의 다중 워커와 리로더는 자식 프로세스에서 앱을 시작한다.
        if parent_process() is not None:
            raise RuntimeError("In-memory session generations require one worker without reload")
        db.open()
        _log_schema(db)
        sweeper = asyncio.create_task(_sweep_forever(store, settings.session_sweep_interval_s))
        # 예약 수집은 SCHEDULER_ENABLED=true일 때만 돈다(기본 비활성). 회차는 DB에서 한 프로세스만 차지한다.
        planner = asyncio.create_task(_schedule_forever(app.state.scheduler, settings.scheduler_tick_s)) if settings.scheduler_enabled else None
        try:
            yield
        finally:
            for task in (sweeper, planner):
                if task is not None:
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await task
            db.close()

    app = FastAPI(
        title="MoveHome API",
        version="0.1.0",
        description="부산 전입자 정착 안내 서비스 백엔드. 계약은 docs/API_CONTRACT.md 초안 기준(미합의 항목 포함).",
        lifespan=lifespan,
        dependencies=[Depends(touch_session)],
        docs_url="/api/docs" if settings.app_env != "production" else None,
        redoc_url=None,
        openapi_url="/api/openapi.json" if settings.app_env != "production" else None,
    )
    app.state.settings = settings
    app.state.db = db
    app.state.sessions = store
    app.state.vector = VectorHolder(settings)
    # DATA-06 카카오 로컬 API(COMP-10). 설정만 읽고 외부 호출은 하지 않는다. 꺼져 있거나 실패해도 다른 기능은 그대로 동작한다.
    app.state.map_service = MapService.from_settings(settings, db=db)
    provider = ai_provider
    if provider is None and settings.ai_enabled:
        from .quota import DailyCallQuota
        provider = GroqProvider(settings.groq_api_key, base_url=settings.ai_base_url, reasoning_effort=settings.ai_reasoning_effort,
                                quota=DailyCallQuota(db, "groq", settings.groq_daily_call_limit), response_format=settings.ai_text_response_format)
    if settings.groq_api_key is not None and not settings.ai_enabled:
        logger.warning("ai_disabled reason=zero_retention_not_confirmed")
    app.state.ai_provider = provider
    def places(conn):
        # 동네 추천 화면과 같은 자료 묶음(시험용 주입 지점 app.state.neighborhood_sources 포함). 운영은 전월세 CSV를 쓰지 않는다.
        from .neighborhoods import db_sources
        factory = getattr(app.state, "neighborhood_sources", None)
        csv_allowed = settings.rent_csv_internal_enabled and settings.app_env == "development"
        return factory(conn) if factory else db_sources(conn, app.state.map_service, rent_csv_allowed=csv_allowed)

    app.state.chat = ChatService(
        settings, db, app.state.vector.client,
        ai=AIService(provider, intent_model=settings.ai_intent_model, text_model=settings.ai_text_model) if provider else None,
        embedder=embedder, places=places, map_service=app.state.map_service,
        rule_intents=settings.chat_rule_intents and settings.app_env != "production",
    )

    # 사진 분석(COMP-08). 외부 VLM 전송은 기본 차단(app/vision.py blocked_reason).
    # 답변 ID 서명(FR-019). 키가 없으면 프로세스마다 새로 만든다.
    key = settings.feedback_signing_key.get_secret_value().encode() if settings.feedback_signing_key else None
    app.state.feedback = FeedbackSigner(key)
    if waste_rules is None and db.configured:
        from .waste_guide import DbWasteRules
        waste_rules = DbWasteRules(db)  # DATA-04 실제 저장 규칙(읽기만). 외부 VLM은 계속 차단된다.
    # 로컬 OCR(app/ocr.py): 모델 파일이 있고 IMAGE_LOCAL_OCR_ENABLED=true일 때 외부 전송 없이 분석한다.
    ocr = local_ocr if local_ocr is not None else LocalOcr(settings.ocr_model_dir)
    if image_redactor is None:
        from .vision import load_allowlist
        image_redactor = OcrRedactor(ocr, approved=settings.image_external_approved, min_confidence=settings.ocr_min_confidence,
                                     allowlist=load_allowlist(settings.image_external_allowlist))
    if image_provider is None and isinstance(provider, GroqProvider) and settings.image_external_approved:
        from .vision_provider import GroqVisionProvider
        image_provider = GroqVisionProvider(provider, model=settings.ai_vision_model, reasoning_effort=settings.ai_vision_reasoning_effort,
                                            zero_retention_confirmed=settings.ai_zero_retention_confirmed,
                                            response_format=settings.ai_vision_response_format)
    app.state.image = ImageAnalyzer(settings, provider=image_provider, redactor=image_redactor, waste_rules=waste_rules,
                                    signer=app.state.feedback, local_ocr=ocr)

    # 관리자(NFR-007·FR-018). 기본 비활성. 실행할 수 있는 수집 작업은 admin_jobs.DATASETS의 고정 목록뿐이다.
    app.state.admin_auth = AdminAuth(settings, db)
    app.state.jobs = JobManager(settings, runners=job_runners, blocked=job_blocked)
    app.state.scheduler = Scheduler(settings, db, app.state.jobs)

    install_error_handlers(app)
    app.include_router(health.router)
    app.include_router(session.router)
    app.include_router(admin.router)
    app.include_router(benefits.router)
    app.include_router(data_sources.router)
    app.include_router(schools.router)
    app.include_router(neighborhoods.router)
    app.include_router(locations.router)
    app.include_router(image.router)
    app.include_router(feedback.router)
    app.include_router(chat.router)
    app.include_router(pending.router)

    # 나중에 추가한 미들웨어가 바깥쪽이다: CORS → 요청 처리(로깅·크기·출처) → 라우터
    app.add_middleware(GenerationMiddleware)  # 가장 안쪽: 출처 확인·본문 제한을 통과한 요청만(C2 5차 초기화 세대)
    app.add_middleware(RequestMiddleware, allowed_origins=settings.allowed_origins)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.allowed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Content-Type", "X-MoveHome-Session", "X-MoveHome-Start", "X-MoveHome-Start-Revoke", "X-MoveHome-Admin-CSRF",
                       "X-MoveHome-Generation", "X-MoveHome-Conversation"],
        expose_headers=["X-MoveHome-Session", "X-MoveHome-Session-Closed", "X-MoveHome-Session-Moved", "X-MoveHome-Generation",
                        "X-MoveHome-Generation-Reset", "Retry-After"],
        max_age=600,
    )
    return app
