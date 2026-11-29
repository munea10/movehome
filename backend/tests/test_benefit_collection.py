"""DATA-01 수집기(FR-010·011·017, COMP-11): 페이지네이션·재시도·검증·정제·적재. 모든 값은 합성 데이터다."""
import logging
from datetime import date, datetime

import psycopg
import pytest
from psycopg.rows import dict_row
from pydantic import SecretStr

from app import cli
from app.collectors import CollectError, benefits
from app.collectors.benefits import KST, age_groups, classify_agency, clean, collect, extract, household_types, http_url, source_date
from app.collectors.odcloud import OdcloudClient
from app.repositories import CollectionJobRepository
from tests.conftest import make_settings
from tests.fake_odcloud import CONDITION, DETAIL, KEY, LIST, FakeOdcloud, condition, detail, item, page_body, raw, redirect, slow, status

TODAY = date(2026, 11, 25)
NOW = datetime(2026, 11, 25, 10, tzinfo=KST)
CODES = {name: f"26{i:03d}" for i, name in enumerate(benefits.DISTRICTS)}


@pytest.fixture
def fake():
    server = FakeOdcloud()
    yield server
    server.close()


def make_client(fake, **options):
    values = {"base_url": fake.url, "per_page": 2, "timeout_s": 2, "sleep": lambda s: None} | options
    return OdcloudClient(SecretStr(KEY), **values)


def failure(fake, **options) -> str:
    with pytest.raises(CollectError) as caught:
        extract(make_client(fake, **options), CODES, TODAY)
    return caught.value.code


# ── 클라이언트: 페이지네이션·오류 ───────────────────────────────

def test_reads_every_page(fake):
    fake.fill([item(f"s{i}") for i in range(5)])
    found = extract(make_client(fake), CODES, TODAY)
    assert [r.id for r in found.rows] == [f"s{i}" for i in range(5)]
    assert found.stats["fetched"] == 5 and fake.requests == [(n, p) for n in (LIST, DETAIL, CONDITION) for p in (1, 2, 3)]


def test_server_that_caps_page_size_is_still_read_completely(fake):
    fake.fill([item(f"s{i}") for i in range(4)])
    for name in (LIST, DETAIL, CONDITION):
        rows = fake.data[name]
        for page in range(1, 5):
            fake.fail(name, page, lambda h, rows=rows, page=page: h.reply(200, page_body(rows, page, 1)))
    assert len(extract(make_client(fake, per_page=100), CODES, TODAY).rows) == 4


@pytest.mark.parametrize("name", [LIST, DETAIL, CONDITION])
def test_temporary_errors_are_retried_then_succeed(fake, name):
    fake.fill([item("s1"), item("s2"), item("s3")])
    fake.fail(name, 2, status(500))
    fake.fail(name, 2, status(503))
    assert len(extract(make_client(fake), CODES, TODAY).rows) == 3
    assert fake.requests.count((name, 2)) == 3


def test_retries_are_limited(fake):
    fake.fill([item("s1")])
    fake.fail(LIST, 1, status(500), times=10)
    assert failure(fake) == "SOURCE_UNAVAILABLE"
    assert fake.requests.count((LIST, 1)) == 3


def test_timeout(fake):
    fake.fill([item("s1")])
    fake.fail(LIST, 1, slow(1), times=5)
    assert failure(fake, timeout_s=0.2, retries=1) == "SOURCE_TIMEOUT"
    assert fake.requests.count((LIST, 1)) == 2


def test_auth_error_is_not_retried(fake):
    fake.fill([item("s1")])
    fake.fail(LIST, 1, status(401, {"code": -401, "msg": "합성"}))
    assert failure(fake) == "AUTH_FAILED"
    assert len(fake.requests) == 1


@pytest.mark.parametrize(
    ("action", "code"),
    [
        (status(200, {"code": -401, "msg": "합성"}), "AUTH_FAILED"),
        (status(200, {"code": -9, "msg": "합성"}), "SOURCE_ERROR"),
        (raw(b"<OpenAPI><returnAuthMsg>SERVICE_KEY_IS_NOT_REGISTERED_ERROR</returnAuthMsg></OpenAPI>"), "AUTH_FAILED"),
        (raw(b"<OpenAPI>LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS_ERROR</OpenAPI>"), "SOURCE_QUOTA"),
        (raw(b"<html>bad gateway</html>"), "SOURCE_BAD_RESPONSE"),
        (raw(b""), "SOURCE_BAD_RESPONSE"),
        (status(200, []), "SOURCE_BAD_RESPONSE"),
        (status(200, {"page": 1, "totalCount": "5", "data": []}), "SOURCE_BAD_RESPONSE"),
        (status(200, {"page": 1, "totalCount": 1, "data": ["문자열"]}), "SOURCE_BAD_RESPONSE"),
        (status(200, {"page": 1, "totalCount": 1, "data": {}}), "SOURCE_BAD_RESPONSE"),
        (status(200, {"page": 2, "totalCount": 1, "currentCount": 1, "data": [item("s1")]}), "SOURCE_BAD_RESPONSE"),
        (status(200, {"page": 1, "totalCount": 1, "currentCount": 2, "data": [item("s1")]}), "SOURCE_BAD_RESPONSE"),
        (status(404), "SOURCE_BAD_RESPONSE"),
        (status(200, {"page": 1, "totalCount": 0, "currentCount": 0, "data": []}), "SOURCE_EMPTY"),
        (status(200, {"page": 1, "totalCount": 9, "currentCount": 0, "data": []}), "SOURCE_PARTIAL"),
    ],
)
def test_bad_responses_fail_with_fixed_codes(fake, action, code):
    fake.fill([item("s1")])
    fake.fail(LIST, 1, action)
    assert failure(fake) == code


def test_per_second_limit_is_retried(fake):
    fake.fill([item("s1")])
    fake.fail(LIST, 1, raw(b"<OpenAPI>LIMITED_NUMBER_OF_SERVICE_REQUESTS_PER_SECOND_EXCEEDS_ERROR</OpenAPI>"))
    assert len(extract(make_client(fake), CODES, TODAY).rows) == 1


def test_missing_later_page_is_not_treated_as_success(fake):
    fake.fill([item(f"s{i}") for i in range(4)])
    fake.fail(LIST, 2, status(200, {"page": 2, "totalCount": 4, "currentCount": 0, "data": []}))
    assert failure(fake) == "SOURCE_PARTIAL"


@pytest.mark.parametrize("name", [LIST, DETAIL, CONDITION])
@pytest.mark.parametrize(
    ("page", "change", "code"),
    [
        (2, {"totalCount": 2}, "SOURCE_CHANGED"), (2, {"totalCount": 4}, "SOURCE_CHANGED"), (3, {"totalCount": 4}, "SOURCE_CHANGED"),
        (2, {"totalCount": 5, "perPage": 1}, "SOURCE_CHANGED"), (2, {"totalCount": 5, "perPage": 2, "short": 1}, "SOURCE_PARTIAL"),
        (1, {"totalCount": 5, "perPage": 2, "short": 1}, "SOURCE_PARTIAL"), (3, {"totalCount": 5, "perPage": 2, "extra": 1}, "SOURCE_PARTIAL"),
        (1, {"perPage": 3}, "SOURCE_BAD_RESPONSE"), (1, {"perPage": 0}, "SOURCE_BAD_RESPONSE"), (1, {"perPage": "2"}, "SOURCE_BAD_RESPONSE"),
    ],
)
def test_page_count_must_stay_consistent(fake, name, page, change, code):
    """페이지마다 전체 건수·페이지 크기·행 수가 공식 계약과 정확히 맞아야 완전한 수집이다."""
    fake.fill([item(f"s{i}") for i in range(5)])
    body = page_body(fake.data[name], page, 2) | {k: v for k, v in change.items() if k in ("totalCount", "perPage")}
    if "short" in change:
        body["data"] = body["data"][:-1]
    if "extra" in change:
        body["data"] = body["data"] + [detail(item("more")) | item("more") | condition("more")]
    body["currentCount"] = len(body["data"])
    fake.fail(name, page, status(200, body))
    assert failure(fake) == code


@pytest.mark.parametrize("name", [LIST, DETAIL, CONDITION])
@pytest.mark.parametrize("service_id", ["s1", "", None])
def test_duplicate_or_missing_id_is_not_complete(fake, name, service_id):
    fake.fill([item(f"s{i}") for i in range(5)])
    fake.data[name][3] = fake.data[name][3] | {"서비스ID": service_id}  # 건수는 그대로 5건
    assert failure(fake) == "SOURCE_PARTIAL"


def test_server_repeating_the_same_page_is_detected(fake):
    fake.fill([item(f"s{i}") for i in range(8)])
    first = fake.data[LIST][:2]
    for page in (2, 3, 4):
        fake.fail(LIST, page, status(200, {"page": page, "perPage": 2, "totalCount": 8, "currentCount": 2, "data": first}))
    assert failure(fake) == "SOURCE_PARTIAL"


def test_redirect_is_not_followed(fake):
    other = FakeOdcloud()
    try:
        fake.fill([item("s1")])
        fake.fail(LIST, 1, redirect(f"{other.url}/gov24/v3/serviceList?page=1&perPage=1"))
        assert failure(fake) == "SOURCE_BAD_RESPONSE"
        assert other.requests == []  # 인증키가 다른 서버로 가지 않는다.
    finally:
        other.close()


def test_encoded_and_decoded_keys_make_the_same_request(fake):
    fake.fill([item("s1")])
    for key in (KEY, "synthetic%2Bkey%2Ffor-test%3D%3D", f"  {KEY}\n"):
        client = OdcloudClient(SecretStr(key), base_url=fake.url, sleep=lambda s: None)
        assert len(extract(client, CODES, TODAY).rows) == 1
    for bad in ("", "  ", "한글키", "a b"):
        with pytest.raises(CollectError) as caught:
            OdcloudClient(SecretStr(bad))
        assert caught.value.code == "AUTH_KEY_INVALID" and caught.value.__cause__ is None


@pytest.mark.parametrize("action", [status(500), status(401), slow(1), raw(b"<html/>"), redirect("http://127.0.0.1:1/x")])
def test_service_key_never_appears_in_logs_or_errors(fake, caplog, action):
    caplog.set_level(logging.DEBUG)
    fake.fill([item("s1")])
    fake.fail(LIST, 1, action, times=5)
    client = make_client(fake, timeout_s=0.2)
    with pytest.raises(CollectError) as caught:
        extract(client, CODES, TODAY)
    chain, exc = [], caught.value
    while exc is not None:
        chain.append(repr(exc))
        exc = exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__)
    for text in (caplog.text, " ".join(chain), repr(client), str(caught.value)):
        for secret in (KEY, "synthetic%2Bkey", "serviceKey"):
            assert secret not in text


def test_unreachable_server_error_has_no_url():
    client = OdcloudClient(SecretStr(KEY), base_url="http://127.0.0.1:1/api", timeout_s=1, retries=0)
    with pytest.raises(CollectError) as caught:
        list(client.rows(benefits.LIST_PATH))
    assert caught.value.code in ("SOURCE_UNAVAILABLE", "SOURCE_TIMEOUT")  # 닫힌 포트에 대한 동작은 운영체제마다 다르다.
    inner = caught.value.__context__
    assert type(inner).__name__ == "_Retryable" and inner.__context__ is None  # 요청 URL이 든 원래 예외가 연결되지 않는다.


# ── 정제 ───────────────────────────────────────────────────

@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("부산광역시", ("city", None)), (" 부산광역시 ", ("city", None)), ("부산광역시 해운대구", ("district", "해운대구")),
        ("부산광역시해운대구", ("district", "해운대구")), ("부산광역시  기장군", ("district", "기장군")),
        ("서울특별시 중구", None), ("중구", None), ("해운대구", None), ("부산교통공사", None), ("부산광역시교육청", None),
        ("부산광역시 해운대구 보건소", None), ("경상남도 부산광역시", None), ("", None), (None, None), (123, None), (["부산광역시"], None),
    ],
)
def test_agency_classification_does_not_guess(name, expected):
    assert classify_agency(name) == expected


def test_only_busan_rows_are_kept_and_held_agencies_are_counted(fake):
    fake.fill([
        item("city"), item("hd", "부산광역시 해운대구"), item("seoul", "서울특별시 중구"), item("edu", "부산광역시교육청"), item("bare", "중구"),
        item("mois", "행정안전부"),
    ])
    found = extract(make_client(fake), CODES, TODAY)
    assert {r.id: (r.level, r.district_code) for r in found.rows} == {"city": ("city", None), "hd": ("district", CODES["해운대구"])}
    assert found.stats["fetched"] == 6 and found.stats["busan"] == 2
    assert dict(found.held_agencies) == {"부산광역시교육청": 1, "중구": 1} and found.stats["held_agencies"] == 2


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        (None, None, []), (19, 34, ["19-34"]), (19, 39, ["19-34", "35-49"]), (65, None, ["65-plus"]), (None, 18, ["under-19"]),
        (18, 44, ["under-19", "19-34", "35-49"]), (13, 19, ["under-19", "19-34"]), (60, 120, ["50-64", "65-plus"]),
        (0, 5, ["under-19"]), (0, 0, []), (40, 20, []), (0, 120, list(benefits.AGE_GROUPS)),
        # 한쪽이라도 범위를 벗어나거나 정수가 아니면 범위를 넓혀 해석하지 않는다.
        (-3, 18, []), (65, 120000, []), (999, 120, []), (True, 18, []), ("65", 120, []), ({}, 120, []), (65, [], []),
    ],
)
def test_age_groups_use_official_values_only(start, end, expected):
    assert age_groups({"JA0110": start, "JA0111": end}) == expected


@pytest.mark.parametrize(
    ("flags", "expected"),
    [
        ({}, []), ({"JA0404": "Y"}, ["single"]), ({"JA0411": "Y"}, ["with-children"]), ({"JA0403": "y", "JA0404": "Y"}, ["single", "with-children", "other"]),
        ({"JA0404": "Y", "JA0410": "Y"}, []), ({"JA0404": "Y", "JA0413": "Y"}, []), ({"JA0404": "N"}, []), ({"JA0404": None}, []),
        ({"JA0404": "예"}, []), ({"JA0403": "Y"}, ["with-children", "other"]),
        # 실제 자료의 조합: 출산만 특정되고 다자녀로 표시(첫째 출생부터 지원) → 제외하지 않음 / 개인특성이 전체 표시(해당없음 포함) → 가구만 본다.
        ({"JA0411": "Y", "JA0303": "Y"}, []), ({"JA0404": "Y", "JA0301": "Y", "JA0302": "Y", "JA0303": "Y", "JA0322": "Y"}, ["single"]),
        ({f"JA04{n}": "Y" for n in ("01", "02", "03", "04", "10", "11", "12", "13", "14")}, []), ({"JA0404": "Y", "JA0412": "Y"}, []),
        ({"JA0414": "Y"}, ["with-children", "other"]),
    ],
)
def test_household_types_only_when_specified(flags, expected):
    assert household_types(flags) == expected


def test_text_url_and_date_cleaning():
    assert clean("  첫 줄 \r\n\r\n\r\n\r\n둘째\x00 줄\t\r") == "첫 줄\n\n둘째 줄"
    assert clean(None) == clean({"a": 1}) == clean([]) == clean(True) == ""
    assert http_url("https://www.example.org/a?b=1") == "https://www.example.org/a?b=1"
    for bad in ("javascript:alert(1)", "www.example.org", "https://user:pw@example.org", "https://", "http://a b", "http://x:99999", "ftp://x", None):
        assert http_url(bad) is None
    assert source_date("20261101093000", TODAY) == source_date("2026-11-01 09:30:00", TODAY) == date(2026, 11, 1)
    for bad in ("20271231", "20261341", "어제", "", None, "19990101"):
        assert source_date(bad, TODAY) is None


def test_original_text_is_kept_and_missing_values_are_not_invented(fake):
    full = item("full", 지원내용="월 20만원\r\n최대 12개월", 선정기준="중위소득 60% 이하", 신청기한="2026.12.31.까지")
    bare = {k: v if k in ("서비스ID", "서비스명", "소관기관명", "상세조회URL") else None for k, v in item("bare").items()}
    fake.fill(
        [full, bare],  # bare: 세 목록에 모두 있고 항목 이름도 있지만 공식 원천의 값이 실제로 비어 있는 정상 행
        details=[
            {"서비스ID": "full", "지원대상": "상세 대상 원문", "구비서류": "신분증", "문의처": "합성과||다른과", "온라인신청사이트URL": "https://apply.example.org"},
            {"서비스ID": "bare", "구비서류": ""},
        ],
        conditions=[{"서비스ID": "full", "JA0110": 19, "JA0111": 34, "JA0404": "Y"}, {"서비스ID": "bare", "JA0110": None}],
    )
    found = extract(make_client(fake), CODES, TODAY)
    row, empty = found.rows
    assert row.target == "상세 대상 원문" and row.summary == "월 20만원\n최대 12개월"
    assert row.content == "월 20만원\n최대 12개월\n\n[선정기준]\n중위소득 60% 이하\n\n[구비서류]\n신분증"
    assert row.apply_method == "방문 신청\n온라인 신청\n온라인 신청: https://apply.example.org" and row.apply_period == "2026.12.31.까지"
    assert row.contact == "합성과\n다른과" and row.base_date == date(2026, 11, 1)
    assert (row.age_groups, row.household_types) == (["19-34"], ["single"])
    assert (empty.target, empty.summary, empty.content, empty.apply_method) == ("", "", "", "")
    assert empty.apply_period is empty.contact is empty.base_date is empty.user_types is None and empty.age_groups == empty.household_types == []


def test_online_address_is_kept_as_original_text(fake):
    values = {"a": "www.bsexample.go.kr", "b": "https://www.example.org/x?menuCd=1&amp;cpath=", "c": "", "d": None}
    fake.fill([item(k, 신청방법="방문") for k in values], details=[{"서비스ID": k, "온라인신청사이트URL": v} for k, v in values.items()])
    assert [r.apply_method for r in extract(make_client(fake), CODES, TODAY).rows] == [
        "방문\n온라인 신청: www.bsexample.go.kr", "방문\n온라인 신청: https://www.example.org/x?menuCd=1&cpath=", "방문", "방문",
    ]


def test_invalid_rows_are_counted_and_skipped(fake):
    good = [item(f"g{i}") for i in range(20)]
    fake.fill(good + [item("bad id!"), item("nourl", 상세조회URL="javascript:alert(1)"), item("notitle", 서비스명=" ")])
    found = extract(make_client(fake), CODES, TODAY)
    assert found.stats == {"fetched": 23, "busan": 23, "valid": 20, "invalid": 3, "duplicates": 0, "held_agencies": 0}
    assert dict(found.invalid_reasons) == {"id": 1, "url": 1, "title": 1}


def test_too_many_invalid_rows_abort(fake):
    fake.fill([item("g1"), item("g2"), item("bad", 상세조회URL=None)])
    assert failure(fake) == "SOURCE_BAD_RESPONSE"


def test_no_busan_rows_abort(fake):
    fake.fill([item("seoul", "서울특별시 중구")])
    assert failure(fake) == "SOURCE_EMPTY"


# ── 적재(실제 PostgreSQL) ──────────────────────────────────

def table(conn):
    return {r["id"]: r for r in conn.execute("SELECT * FROM benefits ORDER BY id").fetchall()}


def last_job(conn):
    return conn.execute("SELECT * FROM collection_jobs ORDER BY created_at DESC, id LIMIT 1").fetchone()


def source(conn):
    return conn.execute("SELECT * FROM data_sources WHERE id = 'DATA-01'").fetchone()


def run(conn, fake):
    return collect(conn, make_client(fake), now=NOW).stats


def expect_failure(conn, fake, code):
    before, before_source = table(conn), source(conn)
    with pytest.raises(CollectError) as caught:
        collect(conn, make_client(fake), now=NOW)
    assert caught.value.code == code
    assert table(conn) == before and source(conn) == before_source  # 기존 정상 데이터 보존
    job = last_job(conn)
    assert (job["status"], job["failure_code"], job["kept_existing_data"]) == ("failed", code, True)


def test_sources_are_registered_as_not_collected(db_conn):
    rows = db_conn.execute("SELECT * FROM data_sources ORDER BY id").fetchall()
    # 통합 후 0001~0014: DATA-03-STD(0006), DATA-05-LOC(0010), ADM-01·02(0012), ADDR-01·DATA-02-CSV(0013), SUPP-01(0004)
    assert [r["id"] for r in rows] == ["ADDR-01", "ADM-01", "ADM-02", "DATA-01", "DATA-02", "DATA-02-CSV", "DATA-03", "DATA-03-STD", "DATA-04", "DATA-05", "DATA-05-LOC", "DATA-06", "DATA-07", "SUPP-01"]
    assert all(r["base_date"] is None and r["collected_at"] is None and r["url"].startswith("https://") for r in rows)


def test_first_collection_stores_rows_source_and_counts(db_conn, fake):
    fake.fill([item("a"), item("b", "부산광역시 해운대구"), item("x", "서울특별시 중구")])
    stats = run(db_conn, fake)
    assert stats | {"inserted": 2, "updated": 0, "unchanged": 0, "withdrawn": 0, "duplicates": 0, "busan": 2, "fetched": 3} == stats
    rows = table(db_conn)
    assert set(rows) == {"a", "b"} and rows["b"]["district_code"] == "26350" and rows["a"]["source_id"] == "DATA-01"
    assert source(db_conn)["base_date"] == TODAY and source(db_conn)["collected_at"] is not None
    job = last_job(db_conn)
    assert (job["status"], job["processed_count"], job["base_date"], job["stats"]) == ("succeeded", 2, TODAY, stats)


def test_recollection_is_idempotent_and_updates_changes(db_conn, fake):
    fake.fill([item("a"), item("b"), item("c")])
    run(db_conn, fake)
    first = table(db_conn)
    again = run(db_conn, fake)
    assert (again["inserted"], again["updated"], again["unchanged"], again["withdrawn"]) == (0, 0, 3, 0)
    same = table(db_conn)
    assert len(same) == 3 and same["a"]["updated_at"] == first["a"]["updated_at"] and same["a"]["collected_at"] > first["a"]["collected_at"]

    fake.fill([item("a", 지원내용="바뀐 내용", 신청기한=None), item("b"), item("d")])
    changed = run(db_conn, fake)
    assert (changed["inserted"], changed["updated"], changed["unchanged"], changed["withdrawn"]) == (1, 1, 1, 1)
    rows = table(db_conn)
    assert rows["a"]["content"] == "바뀐 내용\n\n[구비서류]\n해당없음" and rows["a"]["apply_period"] is None  # 이전 기한이 남지 않는다.
    assert rows["c"]["withdrawn_at"] is not None and rows["c"]["content"] == first["c"]["content"]  # 지우지 않고 제공 종료로만 표시

    fake.fill([item("a", 지원내용="바뀐 내용", 신청기한=None), item("b"), item("c"), item("d")])
    back = run(db_conn, fake)
    assert back["updated"] == 1 and table(db_conn)["c"]["withdrawn_at"] is None


def test_row_that_became_invalid_keeps_previous_value(db_conn, fake):
    fake.fill([item(f"s{i}") for i in range(10)])
    run(db_conn, fake)
    fake.fill([item("s0", 상세조회URL="")] + [item(f"s{i}") for i in range(1, 10)])
    stats = run(db_conn, fake)
    assert stats["invalid"] == 1 and stats["withdrawn"] == 0 and table(db_conn)["s0"]["withdrawn_at"] is None


@pytest.mark.parametrize(
    ("name", "action", "code"),
    [
        (LIST, status(500), "SOURCE_UNAVAILABLE"),
        (DETAIL, raw(b"not json"), "SOURCE_BAD_RESPONSE"),
        (CONDITION, status(401), "AUTH_FAILED"),
        (LIST, status(200, {"page": 1, "totalCount": 0, "currentCount": 0, "data": []}), "SOURCE_EMPTY"),
        (CONDITION, status(200, {"page": 1, "totalCount": 4, "currentCount": 0, "data": []}), "SOURCE_PARTIAL"),
        (DETAIL, status(200, {"page": 1, "totalCount": 0, "currentCount": 0, "data": []}), "SOURCE_INCOMPLETE"),
        (CONDITION, status(200, {"page": 1, "totalCount": 0, "currentCount": 0, "data": []}), "SOURCE_INCOMPLETE"),
    ],
)
def test_failed_collection_keeps_existing_data(db_conn, fake, name, action, code):
    fake.fill([item("a"), item("b")])
    run(db_conn, fake)
    fake.fill([item("a", 지원내용="반영되면 안 되는 값"), item("new")])
    fake.fail(name, 1, action, times=5)
    expect_failure(db_conn, fake, code)
    fake.faults.clear()
    assert run(db_conn, fake)["inserted"] == 1  # 실패 뒤에도 다시 실행할 수 있다.


# ── 불완전한 수집(형식은 정상) ─────────────────────────────

RICH = [
    item("a", 지원내용="월 20만원", 신청기한="2026.01.01~2026.12.31"), item("b", "부산광역시 해운대구", 지원내용="최대 100만원"), item("c", 지원내용="1회 5만원"),
]
RICH_DETAIL = [{"서비스ID": i, "구비서류": f"신분증 {i}"} for i in "abc"]
RICH_CONDITION = [
    {"서비스ID": "a", "JA0110": 19, "JA0111": 34, "JA0410": "Y"}, {"서비스ID": "b", "JA0110": 65, "JA0111": 120, "JA0404": "Y"},
    {"서비스ID": "c", "JA0110": 0, "JA0111": 18, "JA0411": "Y"},
]


@pytest.fixture
def rich(db_conn, fake):
    """지원금·기한·구비서류·연령·가구 조건이 있는 3건(급감 기준 20건 미만)을 적재한 상태"""
    def fill():
        fake.fill([dict(i) for i in RICH], RICH_DETAIL, RICH_CONDITION)
    fill()
    run(db_conn, fake)
    rows = table(db_conn)
    assert rows["a"]["age_groups"] == ["19-34"] and rows["b"]["household_types"] == ["single"] and "신분증 a" in rows["a"]["content"]
    return fill


@pytest.mark.parametrize("names", [(DETAIL,), (CONDITION,), (DETAIL, CONDITION), (LIST,), (LIST, DETAIL), (LIST, CONDITION)])
@pytest.mark.parametrize("missing", ["a", "abc"])
def test_rows_missing_from_one_list_keep_existing_data(db_conn, fake, rich, names, missing):
    for service_id in missing:
        fake.drop(service_id, *names)
    # 목록이 통째로 비면 부산 소관이 없는 것이고, 나머지는 세 목록이 서로 맞지 않는 것이다.
    expect_failure(db_conn, fake, "SOURCE_EMPTY" if missing == "abc" and LIST in names else "SOURCE_INCOMPLETE")
    rich()
    assert run(db_conn, fake) | {"unchanged": 3, "withdrawn": 0} == run(db_conn, fake)  # 정상 응답이면 다시 성공한다.


@pytest.mark.parametrize(
    ("name", "field"),
    [(LIST, "지원내용"), (LIST, "상세조회URL"), (DETAIL, "구비서류"), (DETAIL, "신청기한"), (DETAIL, "소관기관명"), (CONDITION, "JA0110"), (CONDITION, "JA0410")],
)
def test_missing_field_names_are_not_treated_as_empty_values(db_conn, fake, rich, name, field):
    del fake.data[name][0][field]
    expect_failure(db_conn, fake, "SOURCE_INCOMPLETE")


@pytest.mark.parametrize(
    ("name", "fields"),
    [(DETAIL, ["구비서류"]), (DETAIL, ["문의처"]), (DETAIL, ["지원대상", "지원내용"]), (CONDITION, ["JA0110", "JA0111"]), (CONDITION, ["JA0404", "JA0410", "JA0411"]), (LIST, ["지원내용"])],
)
def test_values_blank_across_the_source_are_rejected(db_conn, fake, rich, name, fields):
    for row in fake.data[name][:2]:  # 3건 중 2건
        row.update(dict.fromkeys(fields))
    expect_failure(db_conn, fake, "SOURCE_INCOMPLETE")


def test_value_really_empty_in_one_official_row_is_updated(db_conn, fake, rich):
    fake.data[DETAIL][0].update({"구비서류": None, "신청기한": ""})
    fake.data[LIST][0].update({"신청기한": ""})
    fake.data[CONDITION][0].update({"JA0110": None, "JA0111": None})
    stats = run(db_conn, fake)
    row = table(db_conn)["a"]
    assert (stats["updated"], stats["unchanged"]) == (1, 2)
    assert row["content"] == "월 20만원" and row["apply_period"] is None and row["age_groups"] == []


def test_new_item_without_detail_is_not_stored(db_conn, fake, rich):
    fake.fill([*RICH, item("new")], RICH_DETAIL, RICH_CONDITION)
    for name in (DETAIL, CONDITION):
        fake.drop("new", name)
        expect_failure(db_conn, fake, "SOURCE_INCOMPLETE")
        fake.fill([*RICH, item("new")], RICH_DETAIL, RICH_CONDITION)
    assert run(db_conn, fake)["inserted"] == 1


@pytest.mark.parametrize(
    ("listed", "detailed", "in_condition"),
    [
        ("부산광역시 동구", "부산광역시 영도구", None),  # Codex 재현: 둘 다 부산이지만 다른 구
        ("부산광역시 동구", "부산광역시", None), ("부산광역시", "부산광역시 동구", None), ("부산광역시 동구", "서울특별시 동구", None),
        ("부산광역시 동구", "동구", None), ("부산광역시 동구", "부산광역시교육청", None), ("부산광역시 동구", "", None), ("부산광역시 동구", None, None),
        ("부산광역시 동구", "부산광역시 동구", "부산광역시 영도구"), ("부산광역시 동구", "부산광역시 동구", None),
        ("부산광역시 동구", "부산광역시  동구 ", "부산광역시동구"), ("부산광역시", "부산광역시", None),
    ],
)
def test_agency_must_match_for_the_same_id(db_conn, fake, listed, detailed, in_condition):
    fake.fill([item("a", listed), item("b"), item("c")])
    run(db_conn, fake)
    fake.data[DETAIL][0] |= {"소관기관명": detailed, "지원내용": "다른 기관 금액 999만원"}
    if in_condition is not None:
        fake.data[CONDITION][0]["소관기관명"] = in_condition
    same = benefits.classify_agency(listed) == benefits.classify_agency(detailed) and in_condition in (None, "부산광역시동구")
    if same:
        assert run(db_conn, fake)["updated"] == 1
    else:
        expect_failure(db_conn, fake, "SOURCE_INCOMPLETE")
        assert last_job(db_conn)["stats"]["agency_mismatch"] == 1


def test_blank_agency_in_list_is_incomplete(db_conn, fake, rich):
    fake.data[LIST][1]["소관기관명"] = ""
    expect_failure(db_conn, fake, "SOURCE_INCOMPLETE")


BAD_TEXT = [{"a": 1}, {}, ["신분증"], [], 0, 1, 1.5, True, False]
TYPE_CASES = (
    [(DETAIL, "구비서류", v) for v in BAD_TEXT]  # Codex 재현: 객체를 빈 값으로 보아 구비서류가 사라짐
    + [(CONDITION, f, v) for f in ("JA0110", "JA0111") for v in ({}, {"v": 65}, [], [65], "65", "", "미정", True, False, 65.0)]  # Codex 재현: 연령 객체·배열
    + [(CONDITION, "JA0404", v) for v in ({}, ["Y"], 1, True, "예", "1")]
    + [(LIST, f, {}) for f in ("서비스ID", "서비스명", "소관기관명", "사용자구분", "지원대상", "지원내용", "신청방법", "신청기한", "상세조회URL", "전화문의", "수정일시")]
    + [(DETAIL, f, []) for f in ("서비스ID", "소관기관명", "지원대상", "지원내용", "선정기준", "신청방법", "신청기한", "문의처", "온라인신청사이트URL", "수정일시")]
    + [(CONDITION, "서비스ID", {}), (LIST, "서비스ID", 1), (DETAIL, "수정일시", 20261101), (LIST, "전화문의", 510000000)]
)


@pytest.mark.parametrize(("name", "field", "value"), TYPE_CASES)
def test_wrong_type_is_not_treated_as_empty(db_conn, fake, rich, name, field, value):
    """3건 중 1건(과반 공백 기준 아래)의 자료형만 잘못돼도 반영하지 않는다."""
    fake.data[name][1][field] = value
    expect_failure(db_conn, fake, "SOURCE_BAD_TYPE")
    row = table(db_conn)["b"]
    assert "신분증 b" in row["content"] and row["age_groups"] == ["65-plus"] and row["household_types"] == ["single"]
    assert sum(last_job(db_conn)["stats"].values()) == 1  # 원인 항목의 건수만 남는다.
    rich()
    assert run(db_conn, fake)["unchanged"] == 3  # 정상 응답이면 다시 성공한다.


@pytest.mark.parametrize("bad", [{"소관기관명": {}}, {"소관기관명": ["부산광역시"]}])
def test_wrong_agency_type_in_other_region_row_is_rejected(db_conn, fake, rich, bad):
    """부산이 아닌 것처럼 보이는 행이라도 기관명 자료형이 잘못되면 부산 소관이 빠졌을 수 있다."""
    for name in (LIST, DETAIL):
        fake.fill([*RICH, item("seoul", "서울특별시 중구")], RICH_DETAIL, RICH_CONDITION)
        fake.data[name][-1] |= bad
        expect_failure(db_conn, fake, "SOURCE_BAD_TYPE")


@pytest.mark.parametrize("empty", [None, "", "  "])
def test_null_and_empty_string_are_valid_empty_values(db_conn, fake, rich, empty):
    fake.data[DETAIL][0] |= {"구비서류": empty, "온라인신청사이트URL": empty, "선정기준": empty}
    fake.data[CONDITION][0] |= {"JA0110": None, "JA0111": None, "JA0403": empty}
    stats = run(db_conn, fake)
    row = table(db_conn)["a"]
    assert (stats["updated"], stats["unchanged"]) == (1, 2) and row["content"] == "월 20만원" and row["age_groups"] == []


def test_types_seen_in_official_data_are_accepted(db_conn, fake, rich):
    fake.data[LIST][0] |= {"선정기준": None, "접수기관": None, "조회수": 12}
    fake.data[CONDITION][0] |= {"JA0110": 19, "JA0111": 34, "JA0404": "Y", "JA0410": None, "JA0411": ""}
    assert run(db_conn, fake)["updated"] == 1
    row = table(db_conn)["a"]
    assert row["age_groups"] == ["19-34"] and row["household_types"] == ["single"]


def test_shrinking_total_count_does_not_withdraw(db_conn, fake, rich):
    """Codex 재현: 첫 페이지 3건, 다음 페이지 2건이라고 응답하고 페이지마다 1행씩 있는 경우"""
    client = make_client(fake, per_page=1)
    for name in (LIST, DETAIL, CONDITION):
        fake.fail(name, 2, status(200, page_body(fake.data[name], 2, 1) | {"totalCount": 2}))
    before = table(db_conn)
    with pytest.raises(CollectError) as caught:
        collect(db_conn, client, now=NOW)
    assert caught.value.code == "SOURCE_CHANGED" and table(db_conn) == before
    assert all(r["withdrawn_at"] is None for r in before.values())


def test_complete_result_still_withdraws_removed_service(db_conn, fake, rich):
    fake.drop("c", LIST, DETAIL, CONDITION)
    stats = run(db_conn, fake)
    rows = table(db_conn)
    assert stats["withdrawn"] == 1 and rows["c"]["withdrawn_at"] is not None and rows["c"]["content"].startswith("1회 5만원")
    assert rows["a"]["withdrawn_at"] is rows["b"]["withdrawn_at"] is None


def test_failure_reason_counts_are_recorded(db_conn, fake, rich):
    fake.drop("a", DETAIL)
    expect_failure(db_conn, fake, "SOURCE_INCOMPLETE")
    assert last_job(db_conn)["stats"] == {"missing_detail": 1, "missing_conditions": 0, "missing_list": 0, "agency_mismatch": 0}


def test_sudden_drop_is_rejected(db_conn, fake):
    fake.fill([item(f"s{i}") for i in range(30)])
    run(db_conn, fake)
    fake.fill([item(f"s{i}") for i in range(10)])
    expect_failure(db_conn, fake, "SUSPICIOUS_DROP")


def test_database_error_during_load_rolls_back_everything(db_conn, fake, monkeypatch):
    fake.fill([item("a")])
    run(db_conn, fake)
    fake.fill([item("a", 지원내용="반영되면 안 되는 값"), item("b"), item("c")])
    original = benefits.BenefitRepository.upsert
    monkeypatch.setattr(
        benefits.BenefitRepository, "upsert",
        lambda self, row: self.conn.execute("SELECT 1/0") if row.id == "c" else original(self, row),
    )
    expect_failure(db_conn, fake, "DB_ERROR")


def test_unexpected_error_is_recorded_without_details(db_conn, fake, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(benefits, "extract", lambda *a: (_ for _ in ()).throw(RuntimeError(KEY)))
    expect_failure(db_conn, fake, "INTERNAL_ERROR")
    assert KEY not in caplog.text


def test_interrupted_run_is_recorded(db_conn, fake, monkeypatch):
    monkeypatch.setattr(benefits, "extract", lambda *a: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        collect(db_conn, make_client(fake), now=NOW)
    assert last_job(db_conn)["failure_code"] == "INTERRUPTED"


def test_only_one_run_at_a_time_and_abandoned_run_is_recovered(db_conn, pg_schema, fake):
    _, url = pg_schema
    fake.fill([item("a")])
    jobs = CollectionJobRepository(db_conn)
    queued = jobs.create("benefits", "manual")
    with pytest.raises(CollectError) as caught:  # 다른 쪽이 예약한 작업이 있으면 시작하지 않는다.
        collect(db_conn, make_client(fake), now=NOW)
    assert caught.value.code == "ALREADY_RUNNING"
    jobs.mark_running(queued["id"])
    with psycopg.connect(url, autocommit=True, row_factory=dict_row) as other:
        other.execute("SELECT pg_advisory_lock(%s)", (benefits._LOCK_ID,))
        with pytest.raises(CollectError) as caught:
            collect(db_conn, make_client(fake), now=NOW)
        assert caught.value.code == "ALREADY_RUNNING" and jobs.get(queued["id"])["status"] == "running"
    assert run(db_conn, fake)["inserted"] == 1  # 실행 프로세스가 사라진 작업은 정리하고 진행한다.
    assert jobs.get(queued["id"])["failure_code"] == "ABANDONED"


def test_other_source_rows_are_not_touched(db_conn, fake):
    db_conn.execute("INSERT INTO data_sources (id, name, agency, usage_terms) VALUES ('TEST-01', '합성', '합성', '테스트')")
    db_conn.execute(
        """INSERT INTO benefits (id, title, agency, level, target, summary, content, apply_method, url, source_id)
           VALUES ('a', '다른 출처', '합성', 'city', '-', '-', '-', '-', 'https://example.org', 'TEST-01'),
                  ('z', '다른 출처', '합성', 'city', '-', '-', '-', '-', 'https://example.org', 'TEST-01')"""
    )
    fake.fill([item("a"), item("b")])
    stats = run(db_conn, fake)
    rows = table(db_conn)
    assert stats["conflicts"] == 1 and stats["inserted"] == 1 and last_job(db_conn)["processed_count"] == 1
    assert rows["a"]["title"] == "다른 출처" and rows["z"]["withdrawn_at"] is None


def test_values_are_bound_not_concatenated(db_conn, fake):
    evil = "'); DROP TABLE benefits; --"
    fake.fill([item("a", 서비스명=evil, 지원대상=evil)])
    run(db_conn, fake)
    assert table(db_conn)["a"]["title"] == evil


def test_requires_autocommit_connection(pg_schema, fake):
    _, url = pg_schema
    with psycopg.connect(url, row_factory=dict_row) as conn, pytest.raises(ValueError):
        collect(conn, make_client(fake))


# ── 명령 ───────────────────────────────────────────────────

@pytest.fixture
def cli_env(monkeypatch, fake):
    def configure(**settings):
        values = make_settings(**settings)
        monkeypatch.setattr(cli, "get_settings", lambda: values)
        monkeypatch.setattr(cli, "configure_logging", lambda level: None)
        monkeypatch.setattr(cli, "OdcloudClient", lambda key: OdcloudClient(key, base_url=fake.url, retries=0))
    return configure


def test_cli_without_key_explains_setup(cli_env, capsys):
    for blank in (None, "", "   "):
        cli_env(data_go_kr_service_key=blank)
        assert cli.main(["collect", "benefits"]) == 2
        assert "DATA_GO_KR_SERVICE_KEY" in capsys.readouterr().err


def test_cli_dry_run_does_not_write(cli_env, db_conn, pg_schema, fake, capsys):
    cli_env(data_go_kr_service_key=KEY, database_url=pg_schema[1])
    fake.fill([item("a"), item("e", "부산광역시교육청")])
    assert cli.main(["collect", "benefits", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "부산 소관: 1건" in out and "부산광역시교육청(1)" in out and KEY not in out
    assert table(db_conn) == {} and last_job(db_conn) is None and source(db_conn)["collected_at"] is None


def test_cli_collects_and_reports(cli_env, db_conn, pg_schema, fake, capsys):
    cli_env(data_go_kr_service_key=KEY, database_url=pg_schema[1])
    fake.fill([item("a")])
    assert cli.main(["collect", "benefits"]) == 0
    assert "신규 적재: 1건" in capsys.readouterr().out and set(table(db_conn)) == {"a"}


def test_cli_failure_output_has_no_secret(cli_env, db_conn, pg_schema, fake, capsys):
    cli_env(data_go_kr_service_key="wrong-synthetic-key", database_url=pg_schema[1])
    fake.fill([item("a")])
    assert cli.main(["collect", "benefits"]) == 1
    out = capsys.readouterr()
    assert "AUTH_FAILED" in out.err and "wrong-synthetic-key" not in out.err + out.out
    cli_env(data_go_kr_service_key=KEY, database_url="postgresql://movehome:synthetic-secret@127.0.0.1:1/movehome")
    assert cli.main(["collect", "benefits"]) == 1
    out = capsys.readouterr()
    assert "synthetic-secret" not in out.err + out.out


def test_settings_do_not_print_key():
    settings = make_settings(data_go_kr_service_key=KEY)
    assert KEY not in repr(settings) and KEY not in str(settings.model_dump())
