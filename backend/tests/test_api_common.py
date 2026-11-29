"""공통 API 동작: 상태 확인, 미구현 엔드포인트, 관리자 접근 거부, 오류 형식, 설정 검증."""
import io
import logging

import pytest
from tests.session_client import SessionTestClient as TestClient
from pydantic import ValidationError

from app.main import create_app
from app.routes.pending import PENDING
from tests.conftest import make_settings


def test_live(client):
    assert client.get("/api/health/live").json() == {"status": "ok"}


def test_health_reports_not_configured_as_degraded(client):
    r = client.get("/api/health")
    assert r.status_code == 503
    assert r.json() == {"status": "degraded", "database": "not_configured", "vectorStore": "not_configured"}


def test_health_reports_unreachable_database_without_details():
    settings = make_settings(database_url="postgresql://movehome:synthetic-secret@127.0.0.1:1/movehome", db_connect_timeout_s=1)
    with TestClient(create_app(settings)) as c:
        r = c.get("/api/health")
    assert r.status_code == 503
    assert r.json()["database"] == "unavailable"
    assert "synthetic-secret" not in r.text


def _call(client, method: str, path: str):
    path = path.replace("{benefit_id}", "mock-b1")
    if method == "GET":
        return client.get(path)
    return client.post(path, json={"query": "합성 질문"})


@pytest.mark.parametrize(("method", "path"), [(m, p) for m, p, _ in PENDING])
def test_pending_endpoints_never_return_fake_success(client, method, path):
    r = _call(client, method, path)
    assert r.status_code == 501
    assert r.json() == {"code": "NOT_IMPLEMENTED", "message": "아직 실제 서버에 연결되지 않은 기능이에요.", "retryable": False}
    assert "isMock" not in r.text


def test_image_endpoint_validates_and_never_fakes_success(client):
    """사진 API는 구현됐다(FR-012). 형식이 다른 합성 파일은 사유와 함께 거부하고, 기본 설정에서는 분석을 막아 가짜 결과를 주지 않는다."""
    files = {"image": ("upload.png", io.BytesIO(b"\x89PNG synthetic"), "image/png")}
    r = client.post("/api/chat/image", files=files, data={"query": "합성"})
    assert r.status_code == 415 and r.json()["code"] == "IMAGE_TYPE" and "isMock" not in r.text


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", "/api/admin/login", {"username": "admin", "password": "Mock-인증-아무거나"}),
        ("POST", "/api/admin/jobs", {"dataset": "benefits"}),
        ("GET", "/api/admin/jobs/abc", None),
        ("POST", "/api/admin/logout", None),
    ],
)
def test_admin_api_denied_until_real_auth(client, method, path, body):
    r = client.request(method, path, json=body)
    assert r.status_code == 403
    assert r.json()["code"] == "FORBIDDEN"
    assert "set-cookie" not in r.headers


def test_admin_ignores_mock_flags_and_cookies(client):
    client.cookies.set("mh_admin", "mock-session", path="/api")
    r = client.post("/api/admin/jobs", json={"dataset": "benefits", "isMock": True}, headers={"X-Mock-Auth": "1"})
    assert r.status_code == 403


def test_unknown_route_and_method(client):
    r = client.get("/api/nope")
    assert r.status_code == 404 and r.json()["code"] == "NOT_FOUND"
    r = client.post("/api/health/live")
    assert r.status_code == 405 and r.json()["code"] == "METHOD_NOT_ALLOWED"


def test_unhandled_error_is_generic_and_logs_type_only(store, caplog):
    app = create_app(make_settings(), sessions=store)

    @app.get("/api/_boom")
    def boom():
        raise RuntimeError("합성 비밀 값 010-0000-0000")

    caplog.set_level(logging.INFO)
    with TestClient(app, raise_server_exceptions=False) as c:
        r = c.get("/api/_boom")
    assert r.status_code == 500
    assert r.json() == {"code": "INTERNAL_ERROR", "message": "서버에서 요청을 처리하지 못했어요.", "retryable": False}
    text = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "RuntimeError" in text and "합성 비밀 값" not in text


def test_settings_reject_insecure_production_and_wildcard():
    with pytest.raises(ValidationError):
        make_settings(app_env="production", session_cookie_secure=False)
    with pytest.raises(ValidationError):
        make_settings(cors_origins="*")
    assert make_settings(app_env="production", session_cookie_secure=True).app_env == "production"


def test_secrets_not_in_settings_repr():
    s = make_settings(database_url="postgresql://u:synthetic-secret@h/db")
    assert "synthetic-secret" not in repr(s) and "synthetic-secret" not in str(s.model_dump())


def test_docs_disabled_in_production(store):
    app = create_app(make_settings(app_env="production", session_cookie_secure=True), sessions=store)
    with TestClient(app) as c:
        assert c.get("/api/docs").status_code == 404
        assert c.get("/api/openapi.json").status_code == 404
