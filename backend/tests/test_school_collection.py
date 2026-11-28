"""DATA-05 NEIS 학교기본정보 수집 집중 테스트. 모든 응답은 합성 값이며 실제 NEIS를 부르지 않는다.

- 파싱·필터·정제는 DB 없이, 적재·멱등·보존은 테스트 DB의 임시 스키마(conftest.db_conn)에서 확인한다.
"""
import io
import json
import logging
import urllib.error
from datetime import date, datetime, timezone

import psycopg
import pytest
from pydantic import SecretStr

from app.collectors import CollectError
from app.collectors import schools as sc
from app.collectors.neis import NeisClient, _Retryable
from app.repositories import CollectionJobRepository, DataSourceRepository, SchoolRepository
from tests.fake_neis import KEY, FakeNeis, error_body, page_body, paged, school

TODAY = date(2026, 11, 28)
NOW = datetime(2026, 11, 28, 3, 0, tzinfo=timezone.utc)
CODES = {"해운대구": "26350", "부산진구": "26230", "기장군": "26710"}


def rows(n: int, start: int = 0, **kw) -> list[dict]:
    kinds = ["초등학교", "중학교", "고등학교"]
    return [school(start + i, kind=kinds[i % 3], **kw) for i in range(n)]


# ── NEIS 응답 파싱·페이지 ──
def test_parses_all_pages_with_busan_filter_parameter():
    data = rows(250)
    client = FakeNeis(paged(data, 100))
    got = list(client.rows("schoolInfo", {"ATPT_OFCDC_SC_CODE": "C10"}))
    assert len(got) == 250 and [c[2] for c in client.calls] == [1, 2, 3]
    assert all(c[0] == "schoolInfo" and c[1] == {"ATPT_OFCDC_SC_CODE": "C10"} for c in client.calls)


def test_request_url_has_key_json_and_paging(monkeypatch):
    seen = []

    class Opener:
        def open(self, request, timeout):
            seen.append((request.full_url, timeout))
            # 실제 서버는 Accept: application/json이면 HTTP 500(2026-11-28 확인)이므로 보내지 않는다.
            assert request.get_header("Accept") is None
            return io.BytesIO(json.dumps(page_body([school(1)], 1)).encode())

    client = NeisClient(SecretStr(KEY), page_size=100)
    client._opener = Opener()
    assert len(list(client.rows("schoolInfo", {"ATPT_OFCDC_SC_CODE": "C10"}))) == 1
    url, timeout = seen[0]
    assert url.startswith("https://open.neis.go.kr/hub/schoolInfo?") and "Type=json" in url and "pIndex=1" in url
    assert "pSize=100" in url and "ATPT_OFCDC_SC_CODE=C10" in url and f"KEY={KEY}" in url and timeout == 15


@pytest.mark.parametrize("body, code", [
    (error_body("INFO-200"), "SOURCE_EMPTY"),
    (error_body("INFO-300"), "AUTH_FAILED"),
    (error_body("ERROR-290"), "AUTH_FAILED"),
    (error_body("ERROR-337"), "SOURCE_QUOTA"),
    (error_body("ERROR-300"), "SOURCE_ERROR"),
    (error_body("ERROR-999"), "SOURCE_ERROR"),
    (page_body([school(1)], 1, code="INFO-100"), "SOURCE_ERROR"),
    (page_body([], 0), "SOURCE_EMPTY"),
    ({"schoolInfo": [{"head": []}]}, "SOURCE_BAD_RESPONSE"),
    ({"schoolInfo": [{"head": [{"list_total_count": "3"}, {"RESULT": {"CODE": "INFO-000"}}]}, {"row": []}]}, "SOURCE_BAD_RESPONSE"),
    ({"schoolInfo": [{"head": [{"list_total_count": 1}, {"RESULT": {"CODE": "INFO-000"}}]}, {"row": ["x"]}]}, "SOURCE_BAD_RESPONSE"),
    ({"other": []}, "SOURCE_BAD_RESPONSE"),
    ([1, 2], "SOURCE_BAD_RESPONSE"),
    (b"<html>error</html>", "SOURCE_BAD_RESPONSE"),
    (b"", "SOURCE_BAD_RESPONSE"),
])
def test_error_and_malformed_responses_fail(body, code):
    with pytest.raises(CollectError) as err:
        list(FakeNeis([body]).rows("schoolInfo", {}))
    assert err.value.code == code


def test_server_error_code_is_retried_once_then_fails():
    client = FakeNeis([[error_body("ERROR-500"), error_body("ERROR-500")]])
    with pytest.raises(CollectError) as err:
        list(client.rows("schoolInfo", {}))
    assert err.value.code == "SOURCE_UNAVAILABLE" and len(client.calls) == 2


def test_timeout_retried_once_then_succeeds():
    client = FakeNeis([[_Retryable("SOURCE_TIMEOUT"), page_body([school(1)], 1)]])
    assert len(list(client.rows("schoolInfo", {}))) == 1 and len(client.calls) == 2


@pytest.mark.parametrize("pages, code", [
    ([page_body(rows(100), 150), page_body(rows(40, 100), 150)], "SOURCE_PARTIAL"),  # 둘째 쪽 누락 행
    ([page_body(rows(99), 150), page_body(rows(50, 100), 150)], "SOURCE_PARTIAL"),  # 첫 쪽이 짧음
    ([page_body(rows(100), 150), page_body(rows(50, 100), 151)], "SOURCE_CHANGED"),  # 도중 전체 건수 변경
    ([page_body(rows(100), 150), error_body("INFO-200")], "SOURCE_EMPTY"),  # 둘째 쪽 빈 결과
    ([page_body(rows(100), 150), error_body("ERROR-337")], "SOURCE_QUOTA"),  # 둘째 쪽 한도 초과
])
def test_partial_pages_fail(pages, code):
    with pytest.raises(CollectError) as err:
        list(FakeNeis(pages).rows("schoolInfo", {}))
    assert err.value.code == code


@pytest.mark.parametrize("status, code, calls", [(401, "AUTH_FAILED", 1), (403, "AUTH_FAILED", 1), (429, "SOURCE_QUOTA", 2),
                                                 (500, "SOURCE_UNAVAILABLE", 2), (404, "SOURCE_BAD_RESPONSE", 1)])
def test_http_errors_map_without_key_in_message(status, code, calls, caplog):
    attempts = []

    class Opener:
        def open(self, request, timeout):
            attempts.append(1)
            raise urllib.error.HTTPError(request.full_url, status, "synthetic", {}, io.BytesIO(b""))

    client = NeisClient(SecretStr(KEY), sleep=lambda _s: None)
    client._opener = Opener()
    with caplog.at_level(logging.DEBUG), pytest.raises(CollectError) as err:
        list(client.rows("schoolInfo", {}))
    assert err.value.code == code and len(attempts) == calls
    assert KEY not in repr(err.value.__context__) and KEY not in repr(err.value.__cause__)
    assert KEY not in str(err.value) and KEY not in caplog.text and KEY not in repr(client)


def test_blank_or_invalid_key_is_rejected_before_any_call():
    for value in ("", "   ", "a b", "키"):
        with pytest.raises(CollectError) as err:
            NeisClient(SecretStr(value))
        assert err.value.code == "AUTH_KEY_INVALID"


# ── 정제·필터 ──
def test_normalize_keeps_only_source_values_and_no_coordinates():
    row = sc.normalize(school(1, kind="중학교", district="부산진구"), CODES, TODAY)
    assert row.id == "7150001" and row.level == "middle" and row.kind_name == "중학교"
    assert row.address == "부산광역시 부산진구 합성로 1" and row.zip_code == "48000" and row.address_detail == "(합성동)"
    assert row.district_code == "26230" and row.base_date == date(2026, 10, 20) and row.website == "http://synthetic1.example.kr"
    assert row.establishment_type == "공립" and row.coeducation == "남여공학" and row.high_school_type is None
    assert not hasattr(row, "lat") and not hasattr(row, "lng")


@pytest.mark.parametrize("kind, level", [("초등학교", "elementary"), ("중학교", "middle"), ("고등학교", "high"), ("특수학교", "special"),
                                         ("각종학교", "other"), ("방송통신고등학교", "other"), ("고등기술학교", "other")])
def test_level_only_from_exact_kind(kind, level):
    assert sc.normalize(school(1, kind=kind), CODES, TODAY).level == level


@pytest.mark.parametrize("value, expected", [
    ("http://a.example.kr", "http://a.example.kr"), ("https://a.example.kr/x", "https://a.example.kr/x"),
    ("www.a.example.kr", "http://www.a.example.kr"), ("a.busan.kr/", "http://a.busan.kr/"),
    ("http://", None), ("", None), (None, None), ("javascript:alert(1)", None), ("http://user@a.kr", None),
    ("없음", None), ("http://a b.kr", None), ("localhost", None), ("http://a.kr:99999", None),
])
def test_website_normalization(value, expected):
    assert sc.website(value) == expected


@pytest.mark.parametrize("address, district", [
    ("부산광역시 해운대구 합성로 1", "해운대구"), ("부산광역시 기장군 합성읍 1", "기장군"),
    ("부산광역시 합성구 1", None), ("경상남도 양산시 1", None), ("해운대구 합성로", None),
    ("부산 사상구 합성대로 650 합성학교", "사상구"),  # 실제 원천의 줄임 표기(부산솔빛학교)
])
def test_district_only_from_address_words(address, district):
    assert sc.district_of(address) == district


@pytest.mark.parametrize("value, expected", [("20261020", date(2026, 10, 20)), ("20261301", None), ("2026-10-20", None),
                                             ("20991231", None), ("", None), (None, None)])
def test_source_date(value, expected):
    assert sc.source_date(value, TODAY) == expected


@pytest.mark.parametrize("value, expected", [("20290301", date(2029, 3, 1)), ("19110701", date(1911, 7, 1)), ("20291301", None),
                                             ("", None), (None, None)])
def test_founded_date_allows_future_opening(value, expected):
    assert sc.founded_date(value) == expected


def test_extract_filters_other_offices_and_holds_blank_codes():
    data = rows(30) + [school(900, ATPT_OFCDC_SC_CODE="B10", ATPT_OFCDC_SC_NM="서울특별시교육청"),
                       school(901, SD_SCHUL_CODE="       ", SCHUL_NM="합성(가칭)초등학교")]
    got = sc.extract(FakeNeis(paged(data, 100)), CODES, TODAY)
    assert len(got.rows) == 30 and got.stats["other_office"] == 1 and got.stats["held_no_code"] == 1
    assert got.stats["busan"] == 31 and {r.office_code for r in got.rows} == {"C10"}
    assert got.levels == {"elementary": 10, "middle": 10, "high": 10}


@pytest.mark.parametrize("mutate, code", [
    (lambda d: d.append(dict(d[0])), "SOURCE_PARTIAL"),  # 같은 학교 코드 중복(페이지 밀림)
    (lambda d: d[0].pop("ORG_RDNMA"), "SOURCE_INCOMPLETE"),  # 항목 이름 누락
    (lambda d: d[0].update(SCHUL_NM=123), "SOURCE_BAD_TYPE"),
    (lambda d: d[0].update(LOAD_DTM={"a": 1}), "SOURCE_BAD_TYPE"),
    (lambda d: d[0].update(ATPT_OFCDC_SC_NM="합성교육청"), "SOURCE_BAD_RESPONSE"),  # 코드와 교육청 이름 불일치
    (lambda d: [r.update(SCHUL_KND_SC_NM=None) for r in d], "SOURCE_BAD_RESPONSE"),  # 정제 가능한 행 없음
    (lambda d: [r.update(ATPT_OFCDC_SC_CODE="B10") for r in d], "SOURCE_EMPTY"),  # 부산 학교 없음
])
def test_extract_rejects_bad_source(mutate, code):
    data = rows(30)
    mutate(data)
    with pytest.raises(CollectError) as err:
        sc.extract(FakeNeis(paged(data, 100)), CODES, TODAY)
    assert err.value.code == code


def test_invalid_rows_are_held_with_reason_without_ratio():
    # 학교종류가 비는 등 정제할 수 없는 행은 비율 기준 없이 사유별 건수로만 남기고 적재하지 않는다(주소 없음은 저장, S4).
    data = rows(30)
    for r in data[:12]:
        r["SCHUL_KND_SC_NM"] = None
    got = sc.extract(FakeNeis(paged(data, 100)), CODES, TODAY)
    assert len(got.rows) == 18 and got.invalid_reasons == {"kind": 12} and got.stats["invalid"] == 12


# ── 적재·멱등·보존(테스트 DB 임시 스키마) ──
def _collect(conn, data, page_size=100, now=NOW):
    return sc.collect(conn, FakeNeis(paged(data, page_size), page_size=page_size), now=now)


def _snapshot(conn) -> list[dict]:
    return conn.execute("SELECT * FROM schools ORDER BY id").fetchall()


def test_collect_inserts_then_is_idempotent(db_conn):
    first = _collect(db_conn, rows(40), page_size=15)
    assert first.stats["inserted"] == 40 and first.job["status"] == "succeeded" and first.job["processed_count"] == 40
    before = _snapshot(db_conn)
    assert all(r["lat"] is None and r["lng"] is None for r in before)
    assert {r["district_code"] for r in before} == {"26350"} and before[0]["source_id"] == "DATA-05"
    second = _collect(db_conn, rows(40), page_size=15)
    assert second.stats["unchanged"] == 40 and second.stats["inserted"] == 0
    after = _snapshot(db_conn)
    assert [(r["id"], r["updated_at"], r["name"]) for r in after] == [(r["id"], r["updated_at"], r["name"]) for r in before]
    source = db_conn.execute("SELECT base_date, collected_at FROM data_sources WHERE id = 'DATA-05'").fetchone()
    assert source["base_date"] == TODAY and source["collected_at"] is not None


def test_changed_and_new_schools_are_applied(db_conn):
    _collect(db_conn, rows(40))
    data = rows(40) + rows(2, start=500)
    data[0]["SCHUL_NM"] = "합성개명초등학교"
    result = _collect(db_conn, data)
    assert (result.stats["updated"], result.stats["inserted"], result.stats["unchanged"]) == (1, 2, 39)
    assert SchoolRepository(db_conn).get("7150000")["name"] == "합성개명초등학교"


def test_existing_coordinates_are_never_overwritten(db_conn):
    _collect(db_conn, rows(25))
    db_conn.execute(  # 위치 자료 연결로 들어간 합성 좌표
        """UPDATE schools SET lat = 35.1, lng = 129.1, location_source_id = 'DATA-05-LOC', location_record_id = 'B000000001',
           location_base_date = '2026-10-01', location_address = address, location_file_sha256 = repeat('a', 64), location_linked_at = now()
           WHERE id = '7150000'""")
    data = rows(25)
    data[0]["SCHUL_NM"] = "합성변경초등학교"
    _collect(db_conn, data)
    row = SchoolRepository(db_conn).get("7150000")
    assert (row["lat"], row["lng"], row["name"]) == (35.1, 129.1, "합성변경초등학교")


@pytest.mark.parametrize("label, new_rows", [
    ("정상 형식에서 1곳 누락", rows(39)),
    ("급감(정상 형식의 부분 응답)", rows(20)),
    ("건수는 같지만 기존 1곳이 다른 학교로 바뀜", rows(39) + rows(1, start=500)),
    ("기존 학교의 학교종류가 비어 정제 실패", [dict(r, SCHUL_KND_SC_NM=None) if i == 0 else r for i, r in enumerate(rows(40))]),
    ("기존 학교의 코드가 공백", [dict(r, SD_SCHUL_CODE="       ") if i == 0 else r for i, r in enumerate(rows(40))]),
])
def test_any_unexplained_missing_school_rejects_everything(db_conn, label, new_rows):
    _collect(db_conn, rows(40))
    before = _snapshot(db_conn)
    source_before = db_conn.execute("SELECT base_date, collected_at FROM data_sources WHERE id = 'DATA-05'").fetchone()
    with pytest.raises(CollectError) as err:
        _collect(db_conn, new_rows, now=datetime(2026, 12, 5, tzinfo=timezone.utc))
    assert err.value.code == "SOURCE_MISSING_EXISTING" and err.value.stats["missing_existing"] >= 1, label
    assert _snapshot(db_conn) == before
    assert db_conn.execute("SELECT base_date, collected_at FROM data_sources WHERE id = 'DATA-05'").fetchone() == source_before
    job = CollectionJobRepository(db_conn).latest_per_dataset()[0]
    assert job["status"] == "failed" and job["failure_code"] == "SOURCE_MISSING_EXISTING" and job["kept_existing_data"] is True
    assert db_conn.execute("SELECT count(*) AS n FROM schools WHERE withdrawn_at IS NOT NULL").fetchone()["n"] == 0  # 제공 종료 표시 없음


@pytest.mark.parametrize("pages", [
    [page_body(rows(100), 150), page_body(rows(49, 100), 150)],  # 마지막 쪽 1건 누락
    [page_body(rows(100), 150), error_body("ERROR-500")],  # 둘째 쪽 서버 오류
    [page_body(rows(100), 150), b"<html>"],  # 둘째 쪽 형식 오류
])
def test_page_failure_after_first_page_changes_nothing(db_conn, pages):
    _collect(db_conn, rows(150))
    before = _snapshot(db_conn)
    with pytest.raises(CollectError):
        sc.collect(db_conn, FakeNeis(pages), now=NOW)
    assert _snapshot(db_conn) == before
    assert CollectionJobRepository(db_conn).latest_per_dataset()[0]["kept_existing_data"] is True


def test_db_error_inside_transaction_rolls_back_everything(db_conn, monkeypatch):
    _collect(db_conn, rows(30))
    before = _snapshot(db_conn)
    data = rows(30)
    for r in data:
        r["SCHUL_NM"] += "변경"
    original = SchoolRepository.upsert
    calls = []

    def failing(self, row):
        calls.append(row.id)
        if len(calls) == 10:
            raise psycopg.errors.CheckViolation("synthetic")
        return original(self, row)

    monkeypatch.setattr(SchoolRepository, "upsert", failing)
    with pytest.raises(CollectError) as err:
        _collect(db_conn, data)
    assert err.value.code == "DB_ERROR" and _snapshot(db_conn) == before


def test_other_source_id_conflict_is_not_overwritten(db_conn):
    db_conn.execute(
        "INSERT INTO schools (id, office_code, name, level, address, source_id) VALUES ('7150000', 'X', '다른출처', 'other', '합성', 'DATA-01')"
    )
    result = _collect(db_conn, rows(25))
    assert result.stats["conflicts"] == 1 and result.job["processed_count"] == 24
    assert db_conn.execute("SELECT name FROM schools WHERE id = '7150000'").fetchone()["name"] == "다른출처"


def test_concurrent_collect_is_refused(db_conn, pg_schema):
    _, url = pg_schema
    with psycopg.connect(url, autocommit=True) as other:
        other.execute("SELECT pg_advisory_lock(%s)", (sc._LOCK_ID,))
        with pytest.raises(CollectError) as err:
            _collect(db_conn, rows(5))
        assert err.value.code == "ALREADY_RUNNING"
    assert db_conn.execute("SELECT count(*) AS n FROM schools").fetchone()["n"] == 0


def test_query_by_level_and_district(db_conn):
    data = rows(9) + rows(3, start=100, district="기장군") + [school(200, kind="특수학교", district="기장군")]
    _collect(db_conn, data)
    repo = SchoolRepository(db_conn)
    assert repo.count_by() == 13
    assert repo.count_by(levels=["elementary"]) == 4  # 해운대 3 + 기장 1
    assert repo.count_by(district_code="26710") == 4
    found = repo.search(levels=["special"], district_code="26710")
    assert [(r["name"], r["district_name"], r["lat"]) for r in found] == [("합성200특수학교", "기장군", None)]
    page1, page2 = repo.search(limit=5), repo.search(limit=5, offset=5)
    assert len(page1) == 5 and not {r["id"] for r in page1} & {r["id"] for r in page2}
    with pytest.raises(ValueError):
        repo.search(limit=0)


def test_migration_0009_adds_columns_and_source_terms(db_conn):
    columns = {r["column_name"] for r in db_conn.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_schema = current_schema() AND table_name = 'schools'"
    ).fetchall()}
    assert {"kind_name", "jurisdiction", "address_detail", "zip_code", "phone", "high_school_type", "withdrawn_at", "updated_at"} <= columns
    sources = {r["id"]: r for r in DataSourceRepository(db_conn).list()}
    assert "출처 표시" in sources["DATA-05"]["usage_terms"] and sources["DATA-05"]["collected_at"] is None
    assert "DB에 저장하지 않음" in sources["DATA-06"]["usage_terms"]
    # 카카오 장소 결과를 담는 테이블이 없다(장기 저장 금지).
    tables = {r["table_name"] for r in db_conn.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema()").fetchall()}
    assert not {t for t in tables if "kakao" in t or "place" in t}


# ── CLI ──
def test_cli_requires_neis_key(monkeypatch, capsys):
    from app import cli
    from tests.conftest import make_settings

    monkeypatch.setattr(cli, "get_settings", lambda: make_settings(neis_api_key=None))
    assert cli.main(["collect", "schools", "--dry-run"]) == 2
    assert "NEIS_API_KEY" in capsys.readouterr().err


def test_cli_dry_run_and_failure_output_hide_key(monkeypatch, capsys):
    from app import cli
    from tests.conftest import make_settings

    monkeypatch.setattr(cli, "get_settings", lambda: make_settings(neis_api_key=KEY))
    monkeypatch.setattr(cli, "NeisClient", lambda key: FakeNeis(paged(rows(12), 100)))
    assert cli.main(["collect", "schools", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "정제 성공: 12건" in out and KEY not in out
    monkeypatch.setattr(cli, "NeisClient", lambda key: FakeNeis([error_body("INFO-300")]))
    assert cli.main(["collect", "schools", "--dry-run"]) == 1
    captured = capsys.readouterr()
    assert "AUTH_FAILED" in captured.err and KEY not in captured.err + captured.out
