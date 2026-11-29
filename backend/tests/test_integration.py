"""브랜치 통합 검증(integration/movehome-full). 합성 데이터·테스트 전용 임시 스키마만 쓴다. 외부 API를 호출하지 않는다.

- DB 없이: 라우트 중복·미구현 경로, CLI 하위 명령, 관리자 작업 차단, Groq·카카오 공통 상한 연결(가짜 카운터·합성 전송).
- DB(테스트 임시 스키마): 마이그레이션 신규 적용·0001~0004에서 업그레이드·재실행 무변경·출처 보존, 전월세 API/CSV → 추천 연결,
  실제 저장소(역·행정동) 기반 추천, DATA-04 저장소 → 사진 배출 안내, DB 공통 호출 상한(카카오·Groq).
"""
import json
from collections import Counter
from datetime import date, datetime, timezone

import httpx
import pytest
from tests.session_client import SessionTestClient as TestClient
from pydantic import SecretStr

from app import map_service as ms
from app import neighborhoods as nb
from app.admin_jobs import DATASETS
from app.ai import AIError, GroqProvider
from app.cli import main as cli_main
from app.db.migrate import load_migrations, migrate
from app.main import create_app
from app.quota import DailyCallQuota, QuotaExceeded, QuotaUnavailable
from app.routes.pending import PENDING
from tests.conftest import make_settings


def _routes(routes):
    out = []
    for r in routes:
        if getattr(r, "original_router", None) is not None:
            out += _routes(r.original_router.routes)
        elif hasattr(r, "methods") and hasattr(r, "path"):
            out += [(m, r.path) for m in r.methods if m != "HEAD"]
    return out


# ── DB 없이 ─────────────────────────────────────────────

def test_routes_are_unique_and_pending_only_unimplemented():
    routes = _routes(create_app(make_settings()).router.routes)
    assert [k for k, v in Counter(routes).items() if v > 1] == []
    implemented = {
        ("POST", "/api/chat"), ("POST", "/api/chat/image"), ("POST", "/api/feedback"), ("POST", "/api/benefits"), ("GET", "/api/data-sources"),
        ("POST", "/api/schools/search"), ("POST", "/api/neighborhoods/recommend"), ("POST", "/api/neighborhoods/compare"),
        ("POST", "/api/admin/login"), ("GET", "/api/admin/datasets"), ("POST", "/api/admin/jobs"), ("POST", "/api/session"),
        ("GET", "/api/locations/suggest"),
    }
    assert implemented <= set(routes)
    assert PENDING == []  # 남은 미구현 없음


@pytest.mark.parametrize("argv", [
    ["collect", "benefits", "--help"], ["collect", "documents", "--help"], ["collect", "rent", "--help"], ["collect", "rent-csv", "--help"],
    ["collect", "stations", "--help"], ["collect", "waste", "--help"], ["collect", "schools", "--help"], ["collect", "school-locations", "--help"],
    ["collect", "admin-dongs", "--help"], ["index", "documents", "--help"], ["index", "benefits", "--help"], ["models", "download", "--help"], ["models", "download-ocr", "--help"],
    ["fetch", "stations", "--help"], ["query", "stations-nearest", "--help"], ["create-admin", "--help"],
])
def test_cli_subcommands_all_present(argv):
    with pytest.raises(SystemExit) as done:
        cli_main(argv)
    assert done.value.code == 0  # --help는 정상 종료(명령 없음이면 2)


def test_cli_rejects_unknown_dataset():
    with pytest.raises(SystemExit) as done:
        cli_main(["collect", "kakao"])
    assert done.value.code == 2


def test_admin_job_list_covers_integrated_collectors():
    assert set(DATASETS) == {"benefits", "rent", "stations", "waste", "schools", "documents", "rent_csv", "admin_dongs", "benefits_index", "documents_index"}


def test_rent_lock_ids_are_unique():
    from app import rag_index
    from app.collectors import admin_dongs, benefits, documents, rent, rent_csv, schools, stations, waste
    from app.db import migrate as mig
    ids = [benefits._LOCK_ID, documents._LOCK_ID, rent._LOCK_ID, rent_csv._LOCK_ID, schools._LOCK_ID, stations._LOCK_ID, waste._LOCK_ID,
           admin_dongs._LOCK_ID, rag_index._LOCK_ID, mig._LOCK_ID]
    assert len(ids) == len(set(ids))  # 통합 전 rent와 documents가 같은 번호(7_201_128)였다


def test_rent_csv_cannot_be_enabled_in_production():
    with pytest.raises(ValueError):
        make_settings(app_env="production", session_cookie_secure=True, rent_csv_internal_enabled=True)


class FakeQuota:
    def __init__(self, limit=None, broken=False):
        self.limit, self.broken, self.used = limit, broken, 0

    def acquire(self):
        if self.broken:
            raise QuotaUnavailable()
        if self.limit is not None and self.used >= self.limit:
            raise QuotaExceeded()
        self.used += 1
        return self.used


def _groq(handler, quota):
    sent = []

    def respond(request):
        sent.append(json.loads(request.content))
        return handler(len(sent))
    return GroqProvider(SecretStr("synthetic-key"), base_url="https://synthetic.invalid/v1", transport=httpx.MockTransport(respond), quota=quota), sent


def _ok(_n):
    return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({"intent": "other", "search_query": ""})}, "finish_reason": "stop"}]})


def _ask(provider):
    import time
    return provider.complete_json(purpose="intent", model="m", messages=[{"role": "user", "content": "{}"}],
                                  schema={}, max_tokens=10, deadline=time.monotonic() + 10)


def test_groq_quota_counts_each_attempt_and_blocks_before_sending():
    quota = FakeQuota(limit=1)
    provider, sent = _groq(_ok, quota)
    assert _ask(provider)["intent"] == "other"
    with pytest.raises(AIError) as err:
        _ask(provider)
    assert err.value.kind == "rate_limited" and len(sent) == 1  # 한도를 넘으면 보내지 않는다


def test_groq_retry_also_consumes_quota():
    quota = FakeQuota(limit=1)
    provider, sent = _groq(lambda n: httpx.Response(500) if n == 1 else _ok(n), quota)
    with pytest.raises(AIError) as err:
        _ask(provider)  # 첫 시도 500 → 재시도는 한도 때문에 보내지 않음
    assert err.value.kind == "rate_limited" and len(sent) == 1 and quota.used == 1


def test_groq_quota_store_failure_blocks_without_retry():
    provider, sent = _groq(_ok, FakeQuota(broken=True))
    with pytest.raises(AIError) as err:
        _ask(provider)
    assert err.value.kind == "blocked" and sent == []


class BrokenDb:
    configured = True

    def connection(self):
        raise RuntimeError("synthetic db down")


def test_kakao_limit_store_failure_blocks_and_app_never_uses_process_limit():
    calls = []
    settings = make_settings(kakao_local_enabled=True, kakao_rest_api_key="synthetic-kakao-key")
    svc = ms.MapService.from_settings(settings, transport=lambda *a: calls.append(a) or (200, b"{}"), db=BrokenDb())
    with pytest.raises(ms.MapError) as err:
        svc.nearby("CE7", ms.LatLng(35.17, 129.07), 100)
    assert err.value.code == "MAP_LIMIT_UNAVAILABLE" and calls == []

    class NoDb:
        configured = False
    svc = ms.MapService.from_settings(settings, transport=lambda *a: calls.append(a) or (200, b"{}"), db=NoDb())
    with pytest.raises(ms.MapError) as err:
        svc.nearby("CE7", ms.LatLng(35.17, 129.07), 100)
    assert err.value.code == "MAP_LOCAL_LIMIT" and calls == []  # DB 없으면 상한 0


def test_app_defaults_keep_operational_features_off():
    s = make_settings()
    assert (s.kakao_local_enabled, s.admin_enabled, s.scheduler_enabled, s.image_analysis_enabled, s.rent_csv_internal_enabled,
            s.benefit_collection, s.ai_zero_retention_confirmed) == (False, False, False, False, False, None, False)
    app = create_app(s)
    assert not app.state.map_service.available and app.state.image.blocked_reason() == "disabled"


# ── DB(테스트 임시 스키마) ─────────────────────────────────

def test_upgrade_from_0001_0004_preserves_rows_and_sources(pg_schema):
    import psycopg
    from psycopg.rows import dict_row
    with psycopg.connect(pg_schema[1], autocommit=True, row_factory=dict_row) as conn:
        all_migrations = load_migrations()
        assert [m.version for m in all_migrations] == [f"{n:04d}" for n in range(1, 17)]  # 번호 중복·누락 없음
        assert migrate(conn, [m for m in all_migrations if m.version <= "0004"]) == ["0001", "0002", "0003", "0004"]
        conn.execute("UPDATE data_sources SET base_date = '2026-11-26', collected_at = '2026-11-26T03:00:00+09:00' WHERE id = 'DATA-01'")
        conn.execute("""INSERT INTO benefits (id, title, agency, level, target, summary, content, apply_method, url, source_id)
                        VALUES ('syn1', '합성 혜택', '부산광역시', 'city', '합성', '합성', '합성', '방문', 'https://example.org/1', 'DATA-01')""")
        conn.execute("INSERT INTO collection_jobs (dataset, status, trigger) VALUES ('benefits', 'queued', 'manual')")
        before = conn.execute("SELECT id, base_date, collected_at, usage_terms FROM data_sources WHERE id IN ('DATA-01', 'DATA-07') ORDER BY id").fetchall()
        assert migrate(conn) == [f"{n:04d}" for n in range(5, 17)]
        assert migrate(conn) == []  # 재실행 무변경
        after = conn.execute("SELECT id, base_date, collected_at, usage_terms FROM data_sources WHERE id IN ('DATA-01', 'DATA-07') ORDER BY id").fetchall()
        assert before == after
        assert conn.execute("SELECT count(*) AS n FROM benefits WHERE id = 'syn1'").fetchone()["n"] == 1
        check = conn.execute("SELECT pg_get_constraintdef(oid) AS d FROM pg_constraint WHERE conname = 'collection_jobs_dataset_check' AND conrelid = 'collection_jobs'::regclass").fetchone()["d"]
        assert all(v in check for v in ("benefits", "documents", "admin_dongs", "rent_csv"))  # 0012 → 0013 순서로 넓어짐
        terms = conn.execute("SELECT usage_terms FROM data_sources WHERE id = 'ADM-01'").fetchone()["usage_terms"]
        assert "확인 필요" in terms  # 확인되지 않은 이용 조건을 승인으로 기록하지 않는다


@pytest.fixture
def city(db_conn):
    """합성 행정동 2곳(연계 법정동), 검증 좌표 역 1곳."""
    db_conn.execute("""INSERT INTO admin_dongs (code, district_code, name, lat, lng, source_id, code_base_date, sgis_code, location_source_id,
                           location_base_date, location_method)
                       VALUES ('2626010100', '26260', '합성1동', 35.200, 129.080, 'ADM-01', '2026-11-11', '21010101', 'ADM-02', '2025-06-30', 'sgis_boundary_interior_point'),
                              ('2626010200', '26260', '합성2동', 35.210, 129.090, 'ADM-01', '2026-11-11', '21010102', 'ADM-02', '2025-06-30', 'sgis_boundary_interior_point')""")
    db_conn.execute("""INSERT INTO admin_dong_legal_dongs (admin_code, legal_code, legal_name, code_base_date) VALUES
                       ('2626010100', '2626010100', '합성동', '2026-11-11'), ('2626010200', '2626010200', '합성리', '2026-11-11')""")
    db_conn.execute("""INSERT INTO subway_stations (id, name, line, lat, lng, source_id, scope, coord_status, coord_match, coord_source_id, operator, operator_name)
                       VALUES ('X1', '합성역', '1호선', 35.201, 129.080, 'DATA-03', 'core', 'verified', 'same_source', 'DATA-03', 'BTC', '부산교통공사')""")
    return db_conn


def _api_stats(conn, legal, samples, deposit, monthly):
    conn.execute("""INSERT INTO apt_rent_stats (scope, district_code, legal_dong_name, housing_type, contract_scope, area_band, sample_count,
                        sample_level, deposit_avg, monthly_avg, deposit_median, monthly_median, window_start, window_end, latest_contract, computed_at)
                    VALUES ('legal_dong', '26260', %s, 'monthly', 'all', 'all', %s, 'ok', %s, %s, %s, %s, '2025-11-01', '2026-10-31', '2026-10-30', now())""",
                 (legal, samples, deposit, monthly, deposit, monthly))
    conn.execute("""INSERT INTO apt_rent_stats_runs (id, window_start, window_end, transaction_count, missing_partitions, computed_at)
                    VALUES (1, '2025-11-01', '2026-10-31', 10, 0, now()) ON CONFLICT (id) DO NOTHING""")


def _csv_stats(conn, admin_code, samples, deposit, monthly, unlinked):
    fid = conn.execute("""INSERT INTO apt_rent_csv_files (file_name, sha256, encoding, period_start, period_end, row_count, identical_rows, code_file,
                              code_base_date, status) VALUES ('synthetic.csv', %s, 'cp949', '2025-12-01', '2026-11-27', 10, 0, 'jscode.zip', '2026-11-11', 'active')
                          ON CONFLICT (sha256) DO UPDATE SET status = 'active' RETURNING id""", ("a" * 64,)).fetchone()["id"]
    conn.execute("""INSERT INTO apt_rent_csv_stats (file_id, scope, district_code, area_key, housing_type, contract_scope, area_band, sample_count, sample_level,
                        deposit_avg, monthly_avg, deposit_median, monthly_median, possible_unlinked, window_start, window_end, latest_contract, computed_at)
                    VALUES (%s, 'admin_dong', '26260', %s, 'monthly', 'all', 'all', %s, 'ok', %s, %s, %s, %s, %s, '2025-12-01', '2026-11-27', '2026-11-27', now())""",
                 (fid, admin_code, samples, deposit, monthly, deposit, monthly, unlinked))


CONDITIONS = {"workLocation": "합성역", "householdType": "single", "housingType": "monthly", "budget": {"depositMax": 1000, "monthlyRentMax": 60},
              "facilities": ["subway-area"]}


def _recommend(conn, csv_allowed):
    return nb.recommend(CONDITIONS, nb.db_sources(conn, ms.MapService(None, unavailable_code="MAP_DISABLED"), rent_csv_allowed=csv_allowed))


def test_recommend_uses_api_rent_stats_and_real_station_repository(city):
    _api_stats(city, "합성동", 8, 800, 50)
    _api_stats(city, "합성리", 3, 900, 55)  # 표본 5건 미만 → 근거 부족(추천에서 제외, 값을 만들지 않음)
    result = _recommend(city, csv_allowed=True)
    [item] = result["items"]
    assert item.dong.code == "2626010100" and item.rent.source_id == "DATA-02" and item.rent.samples == 8 and item.rent.period == "2025-11~2026-10"
    assert item.station.name == "합성역" and item.station.distance_m < 200 and item.station.source_id == "DATA-03"
    # 선호 시설이 역세권뿐이라 카카오 검색 없이 역 점수만 쓴다(빠진 구성요소 없음)
    assert result["excludedInsufficientRent"] == 1 and result["missing"] == []


def test_csv_stats_only_with_explicit_dev_setting_and_never_mixed(city):
    _csv_stats(city, "2626010100", 12, 700, 45, unlinked=3)
    blocked = _recommend(city, csv_allowed=False)
    assert blocked["missing"][:1] == ["RENT_NOT_COLLECTED"]  # 기본값: CSV 사용 안 함
    used = _recommend(city, csv_allowed=True)
    [item] = [i for i in used["items"] if i.rent]
    assert item.rent.source_id == "DATA-02-CSV" and item.rent.complete is False and item.rent.unlinked == 3
    assert nb.item_json(item, [])["rent"]["complete"] is False
    _api_stats(city, "합성동", 8, 800, 50)  # API 통계가 생기면 CSV는 쓰지 않는다(합산 금지)
    again = _recommend(city, csv_allowed=True)
    assert {i.rent.source_id for i in again["items"] if i.rent} == {"DATA-02"}


def test_recommend_route_blocks_csv_outside_development(city, pg_schema):
    _csv_stats(city, "2626010100", 12, 700, 45, unlinked=0)
    # 전월세 근거가 없어도 역 기준 부분 추천은 된다. CSV 차단은 rent가 비고 결여 사유가 남는지로 확인한다.
    for env, enabled, used in (("test", True, False), ("development", False, False), ("development", True, True)):
        with TestClient(create_app(make_settings(database_url=pg_schema[1], app_env=env, rent_csv_internal_enabled=enabled))) as client:
            res = client.post("/api/neighborhoods/recommend", json=CONDITIONS)
            assert res.status_code == 200, (env, enabled)
            rents = [n["rent"] for n in res.json()["neighborhoods"]]
            if used:
                assert rents[0]["samples"] == 12 and rents[0]["complete"] is True
            else:
                assert all(r is None for r in rents) and "RENT_NOT_COLLECTED" in res.json()["coverage"]["missing"]


@pytest.fixture
def waste_rules(db_conn):
    def add(zone, target, district="26260"):
        db_conn.execute("""INSERT INTO waste_disposal_rules (district_code, management_area, target_area, waste_type, method, days, days_raw, days_parsed,
                                start_time, end_time, start_time_raw, end_time_raw, uncollected_days, base_date, source_id, zone_key, place)
                           VALUES (%s, %s, %s, 'general', '종량제 봉투에 담아 배출', '{mon,wed,fri}', '월,수,금', true, '19:00', '23:00', '19:00', '23:00',
                                   '토요일', '2026-10-01', 'DATA-04', %s, '집 앞')""", (district, zone, target, (zone + (target or "")).encode().hex()[:64].ljust(64, "0")))
    return add


def _image(client, district):
    from tests.images import multipart, png
    body, ctype = multipart([("image", "upload.png", "image/png", png()), ("district", None, None, district.encode())])
    return client.post("/api/chat/image", content=body, headers={"Content-Type": ctype})


def _vision_app(pg_schema):
    from tests.test_image_api import SyntheticRedactor, SyntheticVLM, waste
    return TestClient(create_app(make_settings(database_url=pg_schema[1], image_analysis_enabled=True),
                                 image_provider=SyntheticVLM(waste("general", "합성 봉지")), image_redactor=SyntheticRedactor()))


def test_waste_photo_uses_real_rule_repository(waste_rules, pg_schema):
    waste_rules("동래구 전역", "동래구")
    with _vision_app(pg_schema) as client:
        body = _image(client, "동래구").json()
    w = body["waste"]
    assert w["status"] == "confirmed" and w["days"] == ["월", "수", "금"] and w["time"] == "19:00~23:00" and w["place"] == "집 앞"
    assert w["exceptions"] == "토요일" and w["baseDate"] == "2026-10-01" and body["sources"][0]["url"].startswith("https://")


@pytest.mark.parametrize("zones", [[("합성구역", "온천1동 일원")], [("가 구역", "동래구"), ("나 구역", "동래구")]])
def test_uncertain_real_rules_are_not_confirmed(waste_rules, pg_schema, zones):
    for zone, target in zones:
        waste_rules(zone, target)
    with _vision_app(pg_schema) as client:
        w = _image(client, "동래구").json()["waste"]
    assert w["status"] == "needs_check" and w["days"] == [] and w["time"] is None and all(z["daysRaw"] == "월,수,금" for z in w["zones"])


def test_waste_photo_without_rules_is_unavailable(db_conn, pg_schema):
    with _vision_app(pg_schema) as client:
        assert _image(client, "중구").json()["waste"]["status"] == "unavailable"


def test_db_quota_shared_for_kakao_with_retries(db_conn, pg_schema):
    from app.db import Database
    db = Database(pg_schema[1])
    db.open()
    try:
        calls = []
        settings = make_settings(kakao_local_enabled=True, kakao_rest_api_key="synthetic-kakao-key", kakao_daily_call_limit=2, kakao_cache_ttl_s=0)

        def transport(url, headers, timeout):
            calls.append(url)
            return 500, b"{}"
        svc = ms.MapService.from_settings(settings, transport=transport, db=db)
        with pytest.raises(ms.MapError):
            svc.nearby("CE7", ms.LatLng(35.17, 129.07), 100)  # 500 → 재시도까지 2회 사용
        other = ms.MapService.from_settings(settings, transport=transport, db=db)  # 다른 워커·재시작
        with pytest.raises(ms.MapError) as err:
            other.nearby("CE7", ms.LatLng(35.17, 129.07), 100)
        assert err.value.code == "MAP_LOCAL_LIMIT" and len(calls) == 2
        row = db_conn.execute("SELECT provider, used FROM external_call_usage").fetchone()
        assert (row["provider"], row["used"]) == ("kakao_local", 2)
    finally:
        db.close()


def test_groq_uses_db_quota_through_app_factory(db_conn, pg_schema):
    app = create_app(make_settings(database_url=pg_schema[1], groq_api_key="synthetic-groq-key", groq_daily_call_limit=0))
    quota = app.state.ai_provider._quota
    assert isinstance(quota, DailyCallQuota) and quota.provider == "groq"
    with pytest.raises(QuotaExceeded):
        quota.acquire()  # 상한 0이면 보내지 않는다(실제 전송 없음)


def test_groq_unused_reservation_returns_slot_to_postgresql(db_conn, pg_schema):
    from app.db import Database

    db = Database(pg_schema[1])
    db.open()
    try:
        quota = DailyCallQuota(db, "groq", 1, synthetic=True)
        release = quota.reserve()
        with pytest.raises(QuotaExceeded):
            quota.acquire()
        release()
        assert quota.used_today() == 0
        assert quota.acquire() == 1
    finally:
        db.close()


def test_settlement_index_switch_needs_explicit_confirmation(capsys):
    """정착 상담 색인 전환은 B 승인 후 --confirm-switch로만 한다(없으면 DB·ChromaDB에 연결하지 않고 멈춘다)."""
    assert cli_main(["index", "documents"]) == 2
    assert "--confirm-switch" in capsys.readouterr().err
