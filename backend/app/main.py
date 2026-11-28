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

from .config import Settings, get_settings
from .db import Database
from .errors import install_error_handlers
from .map_service import MapService
from .middleware import RequestMiddleware, configure_logging
from .routes import admin, benefits, data_sources, health, neighborhoods, pending, schools, session
from .sessions import SessionStore
from .vector_store import VectorStore, connect_chroma

logger = logging.getLogger("movehome")


class VectorHolder:
    """ChromaDB 연결을 늦게 만들고, 실패하면 다음 확인 때 다시 시도한다(서버가 늦게 떠도 앱은 동작)."""

    def __init__(self, settings: Settings):
        self._settings = settings
        self._store: VectorStore | None = None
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
                        self._store = VectorStore(client, self._settings.chroma_collection)
                except Exception as exc:  # noqa: BLE001 - 클라이언트 모드별 연결 오류
                    logger.warning("vector_connect_failed type=%s", type(exc).__name__)
        return self._store

    def status(self) -> str:
        if not self.configured:
            return "not_configured"
        store = self.get()
        return "ok" if store is not None and store.ping() else "unavailable"


def touch_session(request: Request) -> None:
    """세션 쿠키가 붙은 API 요청을 마지막 활동으로 기록한다(30분 미사용 기준). 만료된 세션은 여기서 지워진다."""
    tokens = session.session_tokens(request)
    if tokens:
        request.app.state.sessions.resolve(tokens, touch=True)


async def _sweep_forever(store: SessionStore, interval_s: int) -> None:
    while True:
        await asyncio.sleep(interval_s)
        removed = store.sweep()
        if removed:
            logger.info("session_sweep removed=%d", removed)


def create_app(settings: Settings | None = None, *, database: Database | None = None, sessions: SessionStore | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)
    db = database or Database(
        settings.database_url.get_secret_value() if settings.database_url else None,
        min_size=settings.db_pool_min, max_size=settings.db_pool_max, connect_timeout_s=settings.db_connect_timeout_s,
    )
    store = sessions or SessionStore(settings.session_idle_minutes * 60, max_sessions=settings.session_max_count)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db.open()
        sweeper = asyncio.create_task(_sweep_forever(store, settings.session_sweep_interval_s))
        try:
            yield
        finally:
            sweeper.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await sweeper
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
    app.state.map_service = MapService.from_settings(settings)

    install_error_handlers(app)
    app.include_router(health.router)
    app.include_router(session.router)
    app.include_router(admin.router)
    app.include_router(benefits.router)
    app.include_router(data_sources.router)
    app.include_router(schools.router)
    app.include_router(neighborhoods.router)
    app.include_router(pending.router)

    # 나중에 추가한 미들웨어가 바깥쪽이다: CORS → 요청 처리(로깅·크기·출처) → 라우터
    app.add_middleware(RequestMiddleware, allowed_origins=settings.allowed_origins)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.allowed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Content-Type"],
        max_age=600,
    )
    return app
