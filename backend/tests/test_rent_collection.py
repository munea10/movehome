"""DATA-02 아파트 전월세 수집기·통계(FR-007·009 입력, COMP-06·11). 모든 값은 합성 데이터이며 로컬 XML 서버만 쓴다."""
import logging
import statistics
from datetime import date, datetime
from decimal import Decimal

import psycopg
import pytest
from psycopg.rows import dict_row
from pydantic import SecretStr

from app import cli
from app.collectors import CollectError, rent
from app.collectors.rent import KST, collect, extract, money, normalize, window
from app.collectors.rtms import RtmsClient, parse_page
from app.repositories import CollectionJobRepository, RentRepository
from tests.conftest import make_settings
from tests.fake_rtms import KEY, FakeRtms, gateway_xml, item, page_xml, respond

NOW = datetime(2026, 11, 28, 10, tzinfo=KST)
OCT = date(2026, 10, 1)
ALL = [c for c in cli.DISTRICT_CODES.values()]


@pytest.fixture
def fake():
    server = FakeRtms()
    yield server
    server.close()


def make_client(fake, **options):
    values = {"base_url": fake.url, "rows_per_page": 2, "timeout_s": 2, "sleep": lambda s: None, "min_interval_s": 0} | options
    return RtmsClient(SecretStr(KEY), **values)


def run_extract(fake, districts=("26110",), months=(OCT,), **options):
    return extract(make_client(fake, **options), list(districts), list(months), NOW)


def failure(fake, **options) -> str:
    with pytest.raises(CollectError) as caught:
        run_extract(fake, **options)
    return caught.value.code


# ── 범위: 16개 구·군, 최근 12개월 ─────────────────────────

def test_window_is_twelve_complete_months_before_collection_month():
    months = window(date(2026, 11, 28))
    assert len(months) == 12 and months[0] == date(2025, 11, 1) and months[-1] == date(2026, 10, 1)
    assert window(date(2026, 1, 1), 2) == [date(2025, 11, 1), date(2025, 12, 1)]


def test_cli_district_codes_match_reference_table(db_conn):
    rows = db_conn.execute("SELECT name, code FROM districts").fetchall()
    assert {r["name"]: r["code"] for r in rows} == cli.DISTRICT_CODES and len(rows) == 16


def test_full_run_requests_every_district_and_month_once(db_conn, fake):
    fake.data[("26350", "202610")] = [item("26350", "202610", day=d) for d in (1, 2, 3)]
    result = collect(db_conn, make_client(fake), now=NOW)
    asked = {(lawd, ymd) for lawd, ymd, _, _ in fake.requests}
    assert asked == {(c, m.strftime("%Y%m")) for c in ALL for m in window(NOW.date())}
    assert len(asked) == 192 and result.stats["partitions"] == 192
    assert result.stats["api_calls"] == 192 + 1  # 3건 ÷ 2행 = 2페이지인 단위 하나
    assert result.stats["empty_partitions"] == 191 and result.stats["missing_partitions"] == 0


# ── XML 파싱·단위·전세/월세 ──────────────────────────────

def test_normal_xml_is_parsed_across_pages(fake):
    fake.data[("26110", "202610")] = [item(day=d, deposit=f"{d},000") for d in range(1, 6)]
    found = run_extract(fake)
    rows = found.partitions[0].rows
    assert len(rows) == 5 and found.stats["pages"] == 3
    assert [p for _, _, p, _ in fake.requests] == [1, 2, 3]
    assert sorted(r.deposit_manwon for r in rows) == [1000, 2000, 3000, 4000, 5000]


def test_official_example_values():
    """기술문서 예제 형식: 보증금 50,000(만원), 월세 0, 전용 59.95, 계약구분·종전 보증금 빈 값."""
    stats = rent.Counter()
    row = normalize(item(deposit="50,000", monthly="0", area="59.95", contractType="", preDeposit=""), "26110", OCT, NOW, stats)
    assert (row.deposit_manwon, row.monthly_rent_manwon, row.area_m2) == (50000, 0, Decimal("59.95"))
    assert (row.contract_type, row.prev_deposit_manwon, row.apt_seq) == (None, None, "26110-0001") and not stats


def test_only_the_eight_official_required_fields_are_required():
    stats = rent.Counter()
    optional = ("jibun", "excluUseAr", "floor", "buildYear", "contractTerm", "contractType", "useRRRight", "preDeposit",
                "preMonthlyRent", "roadnm", "roadnmsggcd", "roadnmcd", "roadnmseq", "roadnmbcd", "roadnmbonbun", "roadnmbubun", "aptSeq")
    row = normalize(item(**dict.fromkeys(optional)), "26110", OCT, NOW, stats)  # 선택 항목 모두 누락
    assert (row.area_m2, row.floor, row.build_year, row.jibun, row.apt_seq) == (None, None, None, None, None) and not stats
    blank = normalize(item(**dict.fromkeys(optional, "")), "26110", OCT, NOW, stats)  # 선택 항목 모두 빈 문자열
    assert blank.area_m2 is None and not stats
    for required in ("sggCd", "umdNm", "aptNm", "dealYear", "dealMonth", "dealDay", "deposit", "monthlyRent"):
        with pytest.raises(rent.InvalidRow):
            normalize(item(**{required: None}), "26110", OCT, NOW, stats)


@pytest.mark.parametrize("area", ["0", "84,97", "1000", "약 84"])
def test_unreadable_optional_area_keeps_row_and_counts(area):
    stats = rent.Counter()
    assert normalize(item(area=area), "26110", OCT, NOW, stats).area_m2 is None and stats["area_unrecognized"] == 1


def test_amount_units_and_housing_type():
    stats = rent.Counter()
    jeonse = normalize(item(deposit="32,000", monthly="0"), "26110", OCT, NOW, stats)
    monthly = normalize(item(deposit="1,000", monthly=" 65 "), "26110", OCT, NOW, stats)
    assert (jeonse.deposit_manwon, jeonse.monthly_rent_manwon) == (32000, 0)
    assert (monthly.deposit_manwon, monthly.monthly_rent_manwon) == (1000, 65)
    assert jeonse.area_m2 == Decimal("84.97") and jeonse.contract_date == date(2026, 10, 5)
    assert money("1,234,567", required=True) == 1234567
    for bad in ("1,23", "12,3456", "1.5", "-3", "삼만"):
        with pytest.raises(rent.InvalidRow):
            money(bad, required=True)


def test_housing_type_is_derived_in_db(db_conn, fake):
    fake.data[("26110", "202610")] = [item(day=1, monthly="0"), item(day=2, deposit="500", monthly="40")]
    collect(db_conn, make_client(fake), now=NOW, districts=["26110"], months=1)
    rows = db_conn.execute("SELECT housing_type, deposit_manwon, monthly_rent_manwon FROM apt_rent_transactions ORDER BY 1").fetchall()
    assert [(r["housing_type"], r["deposit_manwon"], r["monthly_rent_manwon"]) for r in rows] == [("jeonse", 30000, 0), ("monthly", 500, 40)]


def test_optional_fields_are_kept_or_left_null():
    stats = rent.Counter()
    row = normalize(item(contractType="갱신", useRRRight="사용", preDeposit="28,000", preMonthlyRent="0", floor="-1",
                         buildYear="", umdCd="10100"), "26110", OCT, NOW, stats)
    assert (row.contract_type, row.renewal_right_used, row.prev_deposit_manwon, row.floor, row.build_year) == ("renewal", True, 28000, -1, None)
    assert row.legal_dong_code == "2611010100"
    other = normalize(item(contractType="기타", useRRRight="모름", floor="지하"), "26110", OCT, NOW, stats)
    assert (other.contract_type, other.renewal_right_used, other.floor, other.legal_dong_code) == (None, None, None, None)
    assert stats["contract_type_unrecognized"] == 1 and stats["renewal_right_unrecognized"] == 1 and stats["floor_unrecognized"] == 1


def test_legal_dong_is_kept_as_is_and_never_mapped_to_admin_dong(db_conn, fake):
    fake.data[("26110", "202610")] = [item(dong="대청동1가"), item(day=6, dong="보수동2가")]
    collect(db_conn, make_client(fake), now=NOW, districts=["26110"], months=1)
    rows = db_conn.execute("SELECT legal_dong_name, admin_dong_code FROM apt_rent_transactions ORDER BY 1").fetchall()
    assert [(r["legal_dong_name"], r["admin_dong_code"]) for r in rows] == [("대청동1가", None), ("보수동2가", None)]


@pytest.mark.parametrize("change, reason", [
    ({"sggCd": "26140"}, "district_mismatch"), ({"dealMonth": "9"}, "month_mismatch"), ({"dealDay": "32"}, "date"),
    ({"deposit": ""}, "deposit_blank"), ({"monthlyRent": None}, "field_missing"), ({"aptNm": " "}, "apartment_blank"),
    ({"dealYear": None}, "field_missing"), ({"umdNm": ""}, "dong_blank"), ({"deposit": "9,999,999"}, "money_range"),
    ({"deposit": "0", "monthlyRent": "0"}, "money_zero"),
])
def test_invalid_rows_are_counted_and_skipped(fake, change, reason):
    fake.data[("26110", "202610")] = [item(day=d) for d in range(1, 25)] + [item(**change)]
    found = run_extract(fake)
    assert found.stats["invalid"] == 1 and found.stats["valid"] == 24 and found.invalid_reasons == {reason: 1}


def test_too_many_invalid_rows_abort(fake):
    fake.data[("26110", "202610")] = [item(day=d) for d in range(1, 10)] + [item(deposit="x")]
    assert failure(fake) == "SOURCE_BAD_RESPONSE"


# ── 페이지 누락·중복 ───────────────────────────────────

def test_missing_rows_on_a_page_fail(fake):
    rows = [item(day=d) for d in range(1, 6)]
    fake.data[("26110", "202610")] = rows
    fake.fail("26110", "202610", 2, respond(page_xml(rows[:3], 2, 2, total=5)))  # 2행이어야 할 페이지에 1행
    assert failure(fake) == "SOURCE_PARTIAL"


def test_total_count_change_between_pages_fails(fake):
    rows = [item(day=d) for d in range(1, 6)]
    fake.data[("26110", "202610")] = rows
    fake.fail("26110", "202610", 2, respond(page_xml(rows, 2, 2, total=7)))
    assert failure(fake) == "SOURCE_CHANGED"


def test_repeated_page_is_detected(fake):
    rows = [item(day=d) for d in range(1, 6)]
    fake.data[("26110", "202610")] = rows
    fake.fail("26110", "202610", 2, respond(page_xml(rows, 1, 2, page_no=2)))  # 1페이지 내용을 2페이지라며 다시 줌
    assert failure(fake) == "SOURCE_PARTIAL"


def test_wrong_page_number_is_rejected(fake):
    rows = [item(day=d) for d in range(1, 6)]
    fake.data[("26110", "202610")] = rows
    fake.fail("26110", "202610", 2, respond(page_xml(rows, 2, 2, page_no=3)))
    assert failure(fake) == "SOURCE_BAD_RESPONSE"


def test_server_capping_page_size_is_still_read_completely(fake):
    fake.data[("26110", "202610")] = [item(day=d) for d in range(1, 8)]
    fake.max_rows = 3
    found = run_extract(fake, rows_per_page=1000)
    assert len(found.partitions[0].rows) == 7 and found.stats["pages"] == 3


def test_page_size_larger_than_requested_is_rejected(fake):
    rows = [item(day=d) for d in range(1, 4)]
    fake.data[("26110", "202610")] = rows
    fake.fail("26110", "202610", 1, respond(page_xml(rows, 1, 3)))
    assert failure(fake) == "SOURCE_BAD_RESPONSE"


def test_identical_contracts_are_all_kept(fake):
    """동·호가 없어 같은 날·같은 조건의 계약 두 건을 구분할 수 없다. 합치지 않는다."""
    fake.data[("26110", "202610")] = [item(), item(), item(day=9)]
    found = run_extract(fake)
    assert len(found.partitions[0].rows) == 3 and found.stats["identical_rows"] == 1


# ── API·인증 오류 ──────────────────────────────────────

@pytest.mark.parametrize("reason, code", [("04", "SOURCE_UNAVAILABLE"), ("01", "SOURCE_UNAVAILABLE"), ("05", "SOURCE_TIMEOUT"), ("23", "SOURCE_QUOTA")])
def test_temporary_gateway_errors_are_retried(fake, reason, code):
    fake.data[("26110", "202610")] = [item()]
    fake.fail("26110", "202610", 1, respond(gateway_xml(reason)), times=2)
    assert len(run_extract(fake).partitions[0].rows) == 1
    fake.fail("26110", "202610", 1, respond(gateway_xml(reason)), times=3)
    assert failure(fake) == code


@pytest.mark.parametrize("reason, code", [
    ("20", "AUTH_DENIED"), ("30", "AUTH_FAILED"), ("31", "AUTH_EXPIRED"), ("22", "SOURCE_QUOTA"), ("10", "SOURCE_BAD_REQUEST"),
    ("12", "SOURCE_NOT_FOUND"), ("29", "SOURCE_BLOCKED"), ("99", "SOURCE_ERROR"),
])
def test_permanent_gateway_errors_are_not_retried(fake, reason, code):
    fake.fail("26110", "202610", 1, respond(gateway_xml(reason)))
    assert failure(fake) == code and len(fake.requests) == 1


def test_wrong_key_is_auth_failure_without_retry(fake):
    client = RtmsClient(SecretStr("other-key"), base_url=fake.url, sleep=lambda s: None, min_interval_s=0)
    with pytest.raises(CollectError) as caught:
        extract(client, ["26110"], [OCT], NOW)
    assert caught.value.code == "AUTH_FAILED" and len(fake.requests) == 1


@pytest.mark.parametrize("status, code, calls", [(401, "AUTH_FAILED", 1), (403, "AUTH_FAILED", 1), (500, "SOURCE_UNAVAILABLE", 3),
                                                 (429, "SOURCE_QUOTA", 3), (404, "SOURCE_BAD_RESPONSE", 1)])
def test_http_errors(fake, status, code, calls):
    fake.fail("26110", "202610", 1, respond(b"<x/>", status), times=3)
    assert failure(fake) == code and len(fake.requests) == calls


def test_application_error_code_fails(fake):
    fake.fail("26110", "202610", 1, respond(page_xml([], 1, 2, code="99", msg="SYNTHETIC")))
    assert failure(fake) == "SOURCE_ERROR"


# 2026-11-28 실제 HTTPS 응답(HTTP 200) 원문 그대로. 인증키·요청 값이 들어 있지 않다.
REAL_04 = (
    '<?xml version="1.0" encoding="UTF-8"?>\n<OpenAPI_ServiceResponse>\n<cmmMsgHeader>\n  <errMsg>HTTP_ERROR</errMsg>\n'
    "  <returnAuthMsg>HTTP 에러</returnAuthMsg>\n  <returnReasonCode>04</returnReasonCode>\n</cmmMsgHeader>\n</OpenAPI_ServiceResponse>\n"
).encode()


def test_real_04_response_is_parsed_and_retried_with_limit(fake):
    fake.fail("26110", "202610", 1, respond(REAL_04), times=3)
    with pytest.raises(CollectError) as caught:
        run_extract(fake)
    assert caught.value.code == "SOURCE_UNAVAILABLE" and caught.value.stats["result_code"] == 4 and len(fake.requests) == 3


def test_only_000_is_success(fake):
    """기술문서의 정상 코드는 000뿐이다. 문서에 없는 00은 정상으로 보지 않는다."""
    fake.fail("26110", "202610", 1, respond(page_xml([item()], 1, 2, code="00")))
    assert failure(fake) == "SOURCE_ERROR"


@pytest.mark.parametrize("code, expected, calls", [
    ("04", "SOURCE_UNAVAILABLE", 3), ("02", "SOURCE_UNAVAILABLE", 3), ("11", "SOURCE_BAD_REQUEST", 1), ("32", "AUTH_ORIGIN_DENIED", 1),
    ("30", "AUTH_FAILED", 1), ("22", "SOURCE_QUOTA", 1),
])
def test_result_codes_in_normal_header_use_the_same_table(fake, code, expected, calls):
    fake.fail("26110", "202610", 1, respond(page_xml([], 1, 2, code=code, msg="SYNTHETIC")), times=3)
    assert failure(fake) == expected and len(fake.requests) == calls


def test_plain_http_is_refused_for_real_hosts():
    with pytest.raises(ValueError):
        RtmsClient(SecretStr(KEY), base_url="http://apis.data.go.kr/1613000/RTMSDataSvcAptRent/getRTMSDataSvcAptRent")
    RtmsClient(SecretStr(KEY))  # 기본 주소는 공식 HTTPS


def test_encoded_key_is_sent_once_encoded_and_double_encoding_is_rejected(fake):
    from urllib.parse import quote
    fake.data[("26110", "202610")] = [item()]
    encoded = quote(KEY, safe="")  # 포털 'Encoding' 키
    assert "%" in encoded and len(run_extract_with_key(fake, encoded).partitions[0].rows) == 1  # 서버는 원래 키를 받음
    assert len(run_extract_with_key(fake, KEY).partitions[0].rows) == 1  # 'Decoding' 키
    with pytest.raises(CollectError) as caught:
        RtmsClient(SecretStr(quote(encoded, safe="")))  # 이중 인코딩
    assert caught.value.code == "AUTH_KEY_INVALID"


def run_extract_with_key(fake, key):
    client = RtmsClient(SecretStr(key), base_url=fake.url, rows_per_page=2, timeout_s=2, sleep=lambda s: None, min_interval_s=0)
    return extract(client, ["26110"], [OCT], NOW)


@pytest.mark.parametrize("body", [
    b"not xml", b"<response><header><resultCode>000</resultCode></header></response>",  # body 없음
    b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "aaaa">]><response>&a;</response>',
    b"<response><header><resultCode>000</resultCode></header><body><totalCount>-1</totalCount></body></response>",
    b"<response><header><resultCode>000</resultCode></header><body><totalCount>2</totalCount><numOfRows>2</numOfRows></body></response>",
    page_xml([item()], 1, 2).replace(b"<aptNm>", b"<aptNm><b>x</b>"),
    page_xml([item()], 1, 2).replace(b"<floor>7</floor>", b"<floor>7</floor><floor>8</floor>"),
    b"<other/>",
])
def test_malformed_or_unsafe_xml_is_rejected(fake, body):
    fake.fail("26110", "202610", 1, respond(body))
    assert failure(fake) == "SOURCE_BAD_RESPONSE"


def test_normal_zero_and_no_data_code_are_recorded_separately(fake):
    found = run_extract(fake)
    assert found.partitions[0].result_code == "000" and found.stats["empty_partitions"] == 1
    assert found.stats["no_data_code_partitions"] == 0
    fake.fail("26110", "202610", 1, respond(page_xml([], 1, 2, code="03", msg="NO_DATA")))
    coded = run_extract(fake)
    assert coded.partitions[0].result_code == "03" and coded.partitions[0].source_total == 0
    assert coded.stats["empty_partitions"] == 0 and coded.stats["no_data_code_partitions"] == 1
    assert coded.partitions[0].digest != found.partitions[0].digest


def test_no_data_code_on_later_page_is_a_change(fake):
    fake.data[("26110", "202610")] = [item(day=d) for d in range(1, 5)]
    fake.fail("26110", "202610", 2, respond(page_xml([], 1, 2, code="03", msg="NO_DATA")))
    assert failure(fake) == "SOURCE_CHANGED"


def test_no_data_code_never_erases_stored_transactions(db_conn, fake):
    fake.data[("26110", "202610")] = [item(day=d) for d in range(1, 4)]  # 3건(급감 기준 20건 미만)
    collect(db_conn, make_client(fake), now=NOW, districts=["26110"], months=1)
    before = snapshot(db_conn)
    fake.fail("26110", "202610", 1, respond(page_xml([], 1, 2, code="03", msg="NO_DATA")))
    with pytest.raises(CollectError) as caught:
        collect(db_conn, make_client(fake), now=NOW, districts=["26110"], months=1)
    assert caught.value.code == "SOURCE_NO_DATA_CONFLICT" and snapshot(db_conn) == before


def test_no_data_code_is_stored_with_its_code(db_conn, fake):
    fake.fail("26110", "202610", 1, respond(page_xml([], 1, 2, code="03", msg="NO_DATA")))
    collect(db_conn, make_client(fake), now=NOW, districts=["26110"], months=1)
    part = db_conn.execute("SELECT result_code, row_count FROM apt_rent_partitions").fetchone()
    assert (part["result_code"], part["row_count"]) == ("03", 0)


def test_service_key_never_appears_in_logs_or_errors(fake, caplog):
    caplog.set_level(logging.DEBUG)
    fake.fail("26110", "202610", 1, respond(gateway_xml("04")), times=3)
    with pytest.raises(CollectError) as caught:
        run_extract(fake)
    texts = caplog.text + str(caught.value) + repr(caught.value.stats) + repr(make_client(fake))
    assert KEY not in texts and "synthetic" not in texts


def test_parse_page_reads_official_shape():
    page = parse_page(page_xml([item(), item(day=7)], 1, 10))
    assert (page.total, page.size, page.page_no, len(page.items)) == (2, 10, 1, 2)
    assert page.items[0]["deposit"] == "30,000"


# ── 저장: 중복 수집·부분 실패 보존 ─────────────────────────

def snapshot(conn):
    tx = conn.execute("SELECT md5(string_agg(t::text, '|' ORDER BY id)) AS h, count(*) AS n FROM apt_rent_transactions t").fetchone()
    st = conn.execute("SELECT md5(string_agg(s::text, '|' ORDER BY s::text)) AS h FROM apt_rent_stats s").fetchone()
    parts = conn.execute("SELECT md5(string_agg(p::text, '|' ORDER BY p::text)) AS h FROM apt_rent_partitions p").fetchone()
    return tx["h"], tx["n"], st["h"], parts["h"]


def seed(fake):
    fake.data[("26110", "202610")] = [item(day=d, deposit=f"{20 + d},000") for d in range(1, 26)]
    fake.data[("26110", "202609")] = [item(ymd="202609", day=d, deposit="500", monthly=str(40 + d)) for d in range(1, 8)]


def test_first_collection_stores_rows_partitions_stats_and_job(db_conn, fake):
    seed(fake)
    result = collect(db_conn, make_client(fake), now=NOW, districts=["26110"], months=2)
    assert result.stats["inserted_rows"] == 32 and result.stats["new_partitions"] == 2
    parts = RentRepository(db_conn).partitions([("26110", OCT), ("26110", date(2026, 9, 1))])
    assert {k[1].month: v["row_count"] for k, v in parts.items()} == {10: 25, 9: 7}
    job = CollectionJobRepository(db_conn).get(result.job["id"])
    assert job["status"] == "succeeded" and job["dataset"] == "rent" and job["processed_count"] == 32
    source = db_conn.execute("SELECT base_date, collected_at FROM data_sources WHERE id = 'DATA-02'").fetchone()
    assert source["base_date"] == date(2026, 11, 28) and source["collected_at"] is not None
    run = RentRepository(db_conn).stats_run()
    assert (run["window_start"], run["window_end"], run["latest_contract"]) == (date(2025, 11, 1), OCT, date(2026, 10, 25))
    assert run["missing_partitions"] == 190  # 1개 구·군 2개월만 받았으므로 나머지는 미수집으로 기록


def test_recollection_of_same_data_changes_nothing(db_conn, fake):
    seed(fake)
    collect(db_conn, make_client(fake), now=NOW, districts=["26110"], months=2)
    before = db_conn.execute("SELECT array_agg(id ORDER BY id) AS ids FROM apt_rent_transactions").fetchone()["ids"]
    again = collect(db_conn, make_client(fake), now=NOW, districts=["26110"], months=2)
    after = db_conn.execute("SELECT array_agg(id ORDER BY id) AS ids FROM apt_rent_transactions").fetchone()["ids"]
    assert before == after and again.stats["unchanged_partitions"] == 2 and again.stats.get("inserted_rows", 0) == 0


def test_source_order_does_not_matter(db_conn, fake):
    seed(fake)
    collect(db_conn, make_client(fake), now=NOW, districts=["26110"], months=2)
    fake.data[("26110", "202610")].reverse()
    assert collect(db_conn, make_client(fake), now=NOW, districts=["26110"], months=2).stats["unchanged_partitions"] == 2


def test_late_reports_replace_only_that_partition(db_conn, fake):
    seed(fake)
    collect(db_conn, make_client(fake), now=NOW, districts=["26110"], months=2)
    sept_ids = db_conn.execute("SELECT array_agg(id ORDER BY id) AS ids FROM apt_rent_transactions WHERE contract_month = '2026-09-01'").fetchone()
    fake.data[("26110", "202610")].append(item(day=28, deposit="40,000"))  # 늦게 신고된 계약
    result = collect(db_conn, make_client(fake), now=NOW, districts=["26110"], months=2)
    assert result.stats["replaced_partitions"] == 1 and result.stats["unchanged_partitions"] == 1
    assert db_conn.execute("SELECT count(*) AS n FROM apt_rent_transactions WHERE contract_month = %s", (OCT,)).fetchone()["n"] == 26
    assert db_conn.execute("SELECT array_agg(id ORDER BY id) AS ids FROM apt_rent_transactions WHERE contract_month = '2026-09-01'").fetchone() == sept_ids


@pytest.mark.parametrize("lawd, ymd, page, body, code", [
    ("26110", "202609", 1, gateway_xml("30"), "AUTH_FAILED"),
    ("26110", "202609", 1, gateway_xml("22"), "SOURCE_QUOTA"),
    ("26110", "202610", 2, b"<broken", "SOURCE_BAD_RESPONSE"),
])
def test_partial_failure_keeps_existing_data(db_conn, fake, lawd, ymd, page, body, code):
    seed(fake)
    collect(db_conn, make_client(fake), now=NOW, districts=["26110"], months=2)
    before = snapshot(db_conn)
    fake.data[("26110", "202610")] = [item(day=d, deposit="99,000") for d in range(1, 26)]  # 바뀐 원천
    fake.fail(lawd, ymd, page, respond(body), times=3)
    with pytest.raises(CollectError) as caught:
        collect(db_conn, make_client(fake), now=NOW, districts=["26110"], months=2)
    assert caught.value.code == code and snapshot(db_conn) == before
    job = db_conn.execute("SELECT * FROM collection_jobs WHERE dataset = 'rent' ORDER BY created_at DESC LIMIT 1").fetchone()
    assert job["status"] == "failed" and job["failure_code"] == code and job["kept_existing_data"] is True
    assert job["stats"]["failed_district"] == 26110


def test_sudden_drop_is_rejected_and_keeps_data(db_conn, fake):
    seed(fake)
    collect(db_conn, make_client(fake), now=NOW, districts=["26110"], months=2)
    before = snapshot(db_conn)
    fake.data[("26110", "202610")] = fake.data[("26110", "202610")][:5]
    with pytest.raises(CollectError) as caught:
        collect(db_conn, make_client(fake), now=NOW, districts=["26110"], months=2)
    assert caught.value.code == "SUSPICIOUS_DROP" and snapshot(db_conn) == before


def test_database_error_during_load_rolls_back_everything(db_conn, fake, monkeypatch):
    seed(fake)
    collect(db_conn, make_client(fake), now=NOW, districts=["26110"], months=2)
    before = snapshot(db_conn)
    fake.data[("26110", "202610")].append(item(day=28))

    def boom(*args, **kwargs):
        raise psycopg.errors.DiskFull("synthetic")

    monkeypatch.setattr(RentRepository, "replace_stats", boom)
    with pytest.raises(CollectError) as caught:
        collect(db_conn, make_client(fake), now=NOW, districts=["26110"], months=2)
    assert caught.value.code == "DB_ERROR" and snapshot(db_conn) == before


def test_only_one_run_at_a_time(db_conn, pg_schema, fake):
    _, url = pg_schema
    with psycopg.connect(url, autocommit=True, row_factory=dict_row) as other:
        other.execute("SELECT pg_advisory_lock(%s)", (rent._LOCK_ID,))
        with pytest.raises(CollectError) as caught:
            collect(db_conn, make_client(fake), now=NOW, districts=["26110"], months=1)
        assert caught.value.code == "ALREADY_RUNNING"


def test_invalid_scope_is_rejected(db_conn, fake):
    for kwargs in ({"districts": ["11110"]}, {"districts": []}, {"months": 13}, {"months": 0}):
        with pytest.raises(CollectError) as caught:
            collect(db_conn, make_client(fake), now=NOW, **kwargs)
        assert caught.value.code == "INVALID_SCOPE"
    assert fake.requests == []


# ── 통계 산식 ─────────────────────────────────────────

def stat(conn, **where):
    base = {"scope": "district", "district_code": "26110", "legal_dong_name": "", "contract_scope": "all", "area_band": "all"} | where
    sql = " AND ".join(f"{k} = %({k})s" for k in base)
    return conn.execute(f"SELECT * FROM apt_rent_stats WHERE {sql}", base).fetchone()


def pct(values, q):
    """PostgreSQL percentile_cont와 같은 선형 보간."""
    s = sorted(values)
    pos = (len(s) - 1) * q
    lo, hi = int(pos), min(int(pos) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def test_jeonse_and_monthly_are_separate_and_use_medians(db_conn, fake):
    jeonse = [10000, 12000, 15000, 18000, 30000, 31000]
    deposits = [500, 1000, 1000, 2000, 3000, 5000, 20000]
    rents = [90, 60, 65, 50, 45, 40, 5]
    fake.data[("26110", "202610")] = (
        [item(day=i + 1, deposit=f"{v:,}") for i, v in enumerate(jeonse)]
        + [item(day=i + 10, deposit=f"{d:,}", monthly=str(r)) for i, (d, r) in enumerate(zip(deposits, rents))]
    )
    collect(db_conn, make_client(fake), now=NOW, districts=["26110"], months=1)
    j, m = stat(db_conn, housing_type="jeonse"), stat(db_conn, housing_type="monthly")
    assert j["sample_count"] == 6 and j["deposit_median"] == Decimal(str(statistics.median(jeonse)))
    assert (j["deposit_p25"], j["deposit_p75"]) == (Decimal(str(pct(jeonse, .25))), Decimal(str(pct(jeonse, .75))))
    assert j["monthly_median"] is None and j["monthly_avg"] is None  # 전세에는 월세 통계가 없다
    assert m["sample_count"] == 7 and m["deposit_median"] == 2000 and m["monthly_median"] == 50
    # 평균(FR-009)과 중앙값을 함께 제공, 전세·월세 각각
    assert j["deposit_avg"] == Decimal(str(round(statistics.mean(jeonse), 1)))
    assert m["deposit_avg"] == Decimal("4642.9") and m["monthly_avg"] == Decimal("50.7")  # 32500/7, 355/7
    assert m["deposit_avg"] != m["deposit_median"]  # 치우친 분포에서 평균과 중앙값이 다름을 그대로 제공
    assert (m["monthly_p25"], m["monthly_p75"]) == (Decimal(str(pct(rents, .25))), Decimal(str(pct(rents, .75))))
    # 전세·월세를 섞은 값이 어디에도 없다
    assert db_conn.execute("SELECT count(*) AS n FROM apt_rent_stats WHERE housing_type NOT IN ('jeonse', 'monthly')").fetchone()["n"] == 0
    assert (j["window_start"], j["window_end"], j["latest_contract"]) == (date(2025, 11, 1), OCT, date(2026, 10, 6))


def test_sample_levels_and_insufficient_hides_medians(db_conn, fake):
    fake.data[("26110", "202610")] = (
        [item(day=d, dong="적은동") for d in range(1, 5)]          # 4건 → insufficient
        + [item(day=d, dong="보통동") for d in range(1, 11)]       # 10건 → low
        + [item(day=(d % 28) + 1, dong="많은동") for d in range(25)]  # 25건 → ok
    )
    collect(db_conn, make_client(fake), now=NOW, districts=["26110"], months=1)
    few = stat(db_conn, scope="legal_dong", legal_dong_name="적은동", housing_type="jeonse")
    assert few["sample_level"] == "insufficient" and few["sample_count"] == 4 and few["deposit_median"] is None
    assert few["deposit_avg"] is None
    assert stat(db_conn, scope="legal_dong", legal_dong_name="보통동", housing_type="jeonse")["sample_level"] == "low"
    assert stat(db_conn, scope="legal_dong", legal_dong_name="많은동", housing_type="jeonse")["sample_level"] == "ok"
    assert stat(db_conn, housing_type="jeonse")["sample_count"] == 39
    assert stat(db_conn, housing_type="monthly") is None  # 월세 거래 없음 → 행 없음


def test_new_contract_and_area_band_scopes(db_conn, fake):
    fake.data[("26110", "202610")] = (
        [item(day=d, area="59.9", deposit="10,000") for d in range(1, 6)]
        + [item(day=d, area="84.9", deposit="20,000", contractType="갱신") for d in range(1, 6)]
        + [item(day=d, area="114.5", deposit="40,000") for d in range(1, 6)]
    )
    collect(db_conn, make_client(fake), now=NOW, districts=["26110"], months=1)
    assert stat(db_conn, housing_type="jeonse")["sample_count"] == 15
    assert stat(db_conn, housing_type="jeonse", contract_scope="new")["sample_count"] == 10
    for band, median in (("le60", 10000), ("60to85", 20000), ("gt85", 40000)):
        row = stat(db_conn, housing_type="jeonse", area_band=band)
        assert row["sample_count"] == 5 and row["deposit_median"] == median
    assert stat(db_conn, housing_type="jeonse", contract_scope="new", area_band="60to85") is None


def test_rows_without_area_count_in_all_band_only(db_conn, fake):
    fake.data[("26110", "202610")] = [item(day=d, area="59.9") for d in range(1, 6)] + [item(day=d, area="") for d in range(1, 4)]
    collect(db_conn, make_client(fake), now=NOW, districts=["26110"], months=1)
    assert stat(db_conn, housing_type="jeonse")["sample_count"] == 8
    assert stat(db_conn, housing_type="jeonse", area_band="le60")["sample_count"] == 5
    assert stat(db_conn, housing_type="jeonse", area_band="gt85") is None
    assert stat(db_conn, housing_type="jeonse")["area_median_m2"] == Decimal("59.90")


def test_stats_use_only_the_window(db_conn, fake):
    fake.data[("26110", "202610")] = [item(day=d, deposit="10,000") for d in range(1, 6)]
    collect(db_conn, make_client(fake), now=NOW, districts=["26110"], months=1)
    # 창 밖(13개월 전) 거래를 직접 넣어도 통계에 들어가지 않는다
    db_conn.execute("""INSERT INTO apt_rent_transactions (district_code, contract_month, seq, legal_dong_name, apartment_name, contract_date,
                       deposit_manwon, monthly_rent_manwon, area_m2, source_id, collected_at)
                       VALUES ('26110', '2025-10-01', 1, '합성동1가', '옛아파트', '2025-10-03', 99999, 0, 84, 'DATA-02', now())""")
    with db_conn.transaction():
        rent.compute_stats(db_conn, window(NOW.date()), ALL, NOW)
    assert stat(db_conn, housing_type="jeonse")["sample_count"] == 5


def test_no_trade_partition_is_distinguished_from_failure(db_conn, fake):
    collect(db_conn, make_client(fake), now=NOW, districts=["26110"], months=1)  # 원천 0건
    repo = RentRepository(db_conn)
    assert repo.district_status("26110", [OCT]) == {"collected": 1, "empty": 1, "missing": 0}
    assert repo.district_status("26140", [OCT]) == {"collected": 0, "empty": 0, "missing": 1}
    assert repo.stats_for("26110") == []


def test_budget_fit_requires_both_deposit_and_monthly_rent(db_conn, fake):
    fake.data[("26110", "202610")] = [
        item(day=1, deposit="500", monthly="80"),     # 보증금만 맞음
        item(day=2, deposit="3,000", monthly="40"),   # 월세만 맞음
        item(day=3, deposit="1,000", monthly="50"),   # 둘 다 맞음
        item(day=4, deposit="20,000", monthly="0"),   # 전세
    ]
    collect(db_conn, make_client(fake), now=NOW, districts=["26110"], months=1)
    repo, (start, end) = RentRepository(db_conn), (date(2025, 11, 1), OCT)
    fit = repo.budget_fit("26110", None, start, end, housing_type="monthly", deposit_max=1000, monthly_max=50)
    assert (fit["total"], fit["fit"], fit["share"], fit["sample_level"]) == (3, 1, 0.3333, "insufficient")
    none = repo.budget_fit("26140", None, start, end, housing_type="monthly", deposit_max=1000, monthly_max=50)
    assert (none["total"], none["share"], none["sample_level"]) == (0, None, "none")
    assert repo.budget_fit("26110", "합성동1가", start, end, housing_type="monthly", deposit_max=None, monthly_max=50)["fit"] == 2
    assert repo.budget_fit("26110", None, start, end, housing_type="jeonse", deposit_max=20000, monthly_max=1)["fit"] == 1
    with pytest.raises(ValueError):
        repo.budget_fit("26110", None, start, end, housing_type="mixed", deposit_max=1, monthly_max=1)


def test_values_are_bound_not_concatenated(db_conn, fake):
    evil = "x'); DROP TABLE apt_rent_transactions; --"
    fake.data[("26110", "202610")] = [item(dong=evil, apt=evil)]
    collect(db_conn, make_client(fake), now=NOW, districts=["26110"], months=1)
    assert RentRepository(db_conn).stats_for("26110", evil)[0]["legal_dong_name"] == evil


# ── DATA-01 호환·CLI ──────────────────────────────────

def test_benefits_and_other_sources_are_not_touched(db_conn, fake):
    db_conn.execute("""INSERT INTO benefits (id, title, agency, level, target, summary, content, apply_method, url, source_id)
                       VALUES ('b1', '합성 혜택', '부산광역시', 'city', '대상', '요약', '내용', '방법', 'https://example.org/b1', 'DATA-01')""")
    db_conn.execute("UPDATE data_sources SET collected_at = '2026-11-26T00:00:00+09', base_date = '2026-11-26' WHERE id = 'DATA-01'")
    before_b = db_conn.execute("SELECT md5(string_agg(b::text, '|')) AS h FROM benefits b").fetchone()
    before_s = db_conn.execute("SELECT md5(d::text) AS h FROM data_sources d WHERE id = 'DATA-01'").fetchone()
    seed(fake)
    collect(db_conn, make_client(fake), now=NOW, districts=["26110"], months=2)
    assert db_conn.execute("SELECT md5(string_agg(b::text, '|')) AS h FROM benefits b").fetchone() == before_b
    assert db_conn.execute("SELECT md5(d::text) AS h FROM data_sources d WHERE id = 'DATA-01'").fetchone() == before_s
    assert db_conn.execute("SELECT count(*) AS n FROM rent_transactions").fetchone()["n"] == 0  # 0001 표는 쓰지 않는다


@pytest.fixture
def cli_env(monkeypatch, fake, pg_schema):
    _, url = pg_schema

    def settings():
        return make_settings(database_url=url, data_go_kr_service_key=KEY)

    monkeypatch.setattr(cli, "get_settings", settings)
    monkeypatch.setattr(cli, "RtmsClient", lambda key: make_client(fake))
    return url


def test_cli_plan_makes_no_calls(cli_env, db_conn, fake, capsys):
    assert cli.main(["collect", "rent", "--plan"]) == 0
    out = capsys.readouterr().out
    assert "수집 단위 192개" in out and "최소 호출 192회" in out and fake.requests == []


def test_cli_rejects_bad_scope(cli_env, capsys):
    assert cli.main(["collect", "rent", "--districts", "11110"]) == 2
    assert cli.main(["collect", "rent", "--months", "13"]) == 2


def test_cli_dry_run_does_not_write(cli_env, db_conn, fake, capsys):
    seed(fake)
    assert cli.main(["collect", "rent", "--dry-run", "--districts", "26110", "--months", "2"]) == 0
    assert "원천 행: 32" in capsys.readouterr().out
    assert db_conn.execute("SELECT count(*) AS n FROM apt_rent_transactions").fetchone()["n"] == 0
    assert db_conn.execute("SELECT count(*) AS n FROM collection_jobs").fetchone()["n"] == 0


def test_cli_collects_and_failure_output_has_no_secret(cli_env, db_conn, fake, capsys):
    seed(fake)
    assert cli.main(["collect", "rent", "--districts", "26110", "--months", "2"]) == 0
    assert "적재 행: 32" in capsys.readouterr().out
    fake.fail("26110", None, 1, respond(gateway_xml("20")))
    assert cli.main(["collect", "rent", "--districts", "26110", "--months", "2"]) == 1
    err = capsys.readouterr().err
    assert "AUTH_DENIED" in err and "기존 데이터는 바꾸지 않았습니다" in err and KEY not in err
