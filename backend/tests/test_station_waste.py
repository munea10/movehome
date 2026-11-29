"""DATA-03 도시철도 역정보·DATA-04 생활쓰레기 배출정보 집중 테스트.

- 합성 자료: 이 파일 안에서 만든 CSV·XLSX(실제 역·규칙처럼 보이는 값도 시험용 합성 값이다).
- 실제 자료: data/raw/stations/<시각>/(fetch stations로 받은 공식 파일)가 있을 때만 실행하고, 없으면 건너뛴다.
- DB 테스트는 테스트 DB의 임시 스키마만 쓴다(conftest).
"""
import csv
import io
import math
import zipfile
from datetime import date, datetime, time, timezone
from xml.sax.saxutils import escape

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.collectors import CollectError, public_files, stations, waste
from app.collectors.public_files import SourceFile
from app.main import create_app
from app.repositories import InvalidCoordinate, StationRepository, WasteRuleRepository, check_coordinate, straight_distance_m
from app.schemas import DISTRICTS
from tests.conftest import make_settings

NOW = datetime(2026, 11, 28, 10, 0, tzinfo=timezone.utc)
CODES = {
    "중구": "26110", "서구": "26140", "동구": "26170", "영도구": "26200", "부산진구": "26230", "동래구": "26260", "남구": "26290",
    "북구": "26320", "해운대구": "26350", "사하구": "26380", "금정구": "26410", "강서구": "26440", "연제구": "26470", "수영구": "26500",
    "사상구": "26530", "기장군": "26710",
}


# ── 합성 원천 파일 ───────────────────────────────────────────────────────────────────────────

def make_xlsx(rows: list[list[str]]) -> bytes:
    def cell(ref: str, value: str) -> str:
        return f'<c r="{ref}" t="inlineStr"><is><t>{escape(value)}</t></is></c>'

    def col(i: int) -> str:
        out = ""
        i += 1
        while i:
            i, r = divmod(i - 1, 26)
            out = chr(65 + r) + out
        return out

    sheet_rows = "".join(
        f'<row r="{n}">' + "".join(cell(f"{col(i)}{n}", v) for i, v in enumerate(row) if v != "") + "</row>"
        for n, row in enumerate(rows, start=1)
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                   'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
                   '<sheet name="s" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>')
        z.writestr("xl/worksheets/sheet1.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                   f"<sheetData>{sheet_rows}</sheetData></worksheet>")
    return buf.getvalue()


STD_HEADER = ["역번호", "역사명", "노선번호", "노선명", "영문역사명", "한자역사명", "환승역구분", "환승노선번호", "환승노선명", "역위도", "역경도",
              "운영기관명", "역사도로명주소", "역사전화번호", "데이터기준일자"]
BTC = "부산광역시 부산교통공사"
L1, L2, L4 = "부산 도시철도 1호선", "부산 도시철도 2호선", "부산 경량도시철도 4호선"


def std_row(no, name, code, line, lat, lng, addr, operator=BTC, transfer=("", ""), base="2022-11-30"):
    kind = "환승역" if transfer[0] else "일반역"
    return [no, name, code, line, "En", "", kind, transfer[0], transfer[1], str(lat), str(lng), operator, addr, "051", base]


SEOMYEON_T = ("S2601+S2602", f"{L1}+{L2}")
DONGNAE_T = ("S2601+L2604", f"{L1}+{L4}")
STD_ROWS = [
    std_row("0119", "서면", "S2601", L1, 35.15778, 129.05917, "부산광역시 부산진구 중앙대로 지하 730", transfer=SEOMYEON_T),
    std_row("0219", "서면", "S2602", L2, 35.15768, 129.058517, "부산광역시 부산진구 부전동 573번지", transfer=SEOMYEON_T),
    std_row("0125", "동래", "S2601", L1, 35.20556, 129.078461, "부산광역시 동래구 중앙대로 1324", transfer=DONGNAE_T),
    std_row("0402", "동래", "L2604", L4, 35.20570, 129.07900, "부산광역시 동래구 충렬대로 지하 147", transfer=DONGNAE_T),
    std_row("0122", "시청(연제)", "S2601", L1, 35.17970, 129.07660, "부산광역시 연제구 중앙대로 지하 1017"),
    std_row("0243", "양산", "S2602", L2, 35.33880, 129.02610, "경상남도 양산시 강변로 441"),
    std_row("8005", "동래역", "I26K6", "동해선", 35.204714, 129.077350, "부산광역시 동래구 낙민동 130-4", operator="한국철도공사", base="2025-04-08"),
    std_row("8018", "서생역", "I26K6", "동해선", 35.346121, 129.29304, "울산시 울주군 서생면", operator="한국철도공사"),
    std_row("0002", "괘법르네시떼", "L48B1", "부산김해경전철", 35.1632616, 128.9776836, "부산광역시 사상구 광장로 9", operator="부산-김해경전철㈜"),
    std_row("0010", "불암", "L48B1", "부산김해경전철", 35.222162, 128.927893, "경상남도 김해시 김해대로 2787", operator="부산-김해경전철㈜"),
    ["9999", "서울역", "S1101", "1호선", "", "", "일반역", "", "", "37.55", "126.97", "서울교통공사", "서울특별시", "", "2024-01-01"],
]
BTC_ROWS = [
    ["1호선", "119", "서면", "Seomyeon", "부산광역시 부산진구 중앙대로 지하 730", "051-678-6119"],
    ["2호선", "219", "서면", "Seomyeon", "부산광역시 부산진구 부전동 573번지", "051-678-6219"],
    ["1호선", "125", "동래", "Dongnae", "부산광역시 동래구 중앙대로 1324", "051-678-6125"],
    ["4호선", "402", "동래", "Dongnae", "부산광역시 동래구충렬대로 지하 147", "051-678-6402"],
    ["1호선", "122", "시청", "City Hall", "부산광역시 연제구 중앙대로 지하 1017", "051-678-6122"],
    ["2호선", "243", "양산", "Yangsan", "경상남도 양산시 강변로 441", "051-678-6243"],
]


def btc_csv(rows, encoding="cp949", header=("호선", "역번호", "역명", "영문", "주소", "전화번호")) -> bytes:
    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(header)
    w.writerows(rows)
    return buf.getvalue().encode(encoding)


def meta(source_id: str, content: bytes, name: str, base: date | None) -> SourceFile:
    return SourceFile(source_id, "https://www.data.go.kr/test", name, public_files.sha256(content), len(content), NOW, base)


def station_sources(btc_rows=BTC_ROWS, std_rows=STD_ROWS, btc_bytes=None, std_bytes=None):
    b = btc_bytes if btc_bytes is not None else btc_csv(btc_rows)
    s = std_bytes if std_bytes is not None else make_xlsx([STD_HEADER, *std_rows])
    return (meta("DATA-03", b, "btc_20261031.csv", date(2026, 10, 31)), b), (meta("DATA-03-STD", s, "std_20260630.xlsx", date(2026, 6, 30)), s)


def by_id(rows):
    return {r.id: r for r in rows}


# ── DATA-03 정제 ──────────────────────────────────────────────────────────────────────────────

def test_station_parsing_links_coordinates_only_with_evidence():
    extracted = stations.extract(*station_sources(), CODES)
    rows = by_id(extracted.rows)
    assert set(rows) == {"BTC-S2601-119", "BTC-S2602-219", "BTC-S2601-125", "BTC-L2604-402", "BTC-S2601-122", "BTC-S2602-243",
                         "KORAIL-I26K6-8005", "BGL-L48B1-0002"}
    city_hall = rows["BTC-S2601-122"]  # 표준데이터 '시청(연제)': 괄호 부기만 다르고 노선·번호·구가 같다
    assert (city_hall.coord_status, city_hall.coord_match, city_hall.lat, city_hall.district_code) == ("verified", "line_number_name", 35.1797, "26470")
    assert rows["BTC-L2604-402"].district_code == "26260"  # 주소 띄어쓰기 누락('동래구충렬대로')
    assert rows["BTC-S2602-243"].scope == "adjacent" and rows["BTC-S2602-243"].district_code is None  # 양산시(부산 밖)
    assert rows["KORAIL-I26K6-8005"].scope == "extended" and rows["KORAIL-I26K6-8005"].operator_name == "한국철도공사"
    assert rows["BGL-L48B1-0002"].operator == "BGL"
    assert extracted.stats["std_outside_busan_KORAIL"] == 1 and extracted.stats["std_outside_busan_BGL"] == 1  # 울산·김해 역 저장 안 함
    assert all(r.base_date == date(2026, 10, 31) for r in rows.values() if r.source_id == "DATA-03")
    assert rows["KORAIL-I26K6-8005"].coord_base_date == date(2025, 4, 8)


def test_transfer_groups_need_transfer_evidence_not_just_same_name():
    rows = by_id(stations.extract(*station_sources(), CODES).rows)
    assert rows["BTC-S2601-119"].transfer_group == rows["BTC-S2602-219"].transfer_group is not None
    assert rows["BTC-S2601-125"].transfer_group == rows["BTC-L2604-402"].transfer_group is not None
    # 동해선 동래역은 이름이 같아도 환승 정보가 서로를 가리키지 않으므로 다른 역이다.
    assert rows["KORAIL-I26K6-8005"].transfer_group is None
    assert rows["BTC-S2601-119"].lat != rows["BTC-S2602-219"].lat  # 환승역도 노선별 좌표를 그대로 둔다


def test_duplicate_station_number_is_resolved_only_by_name_and_address():
    btc = [["2호선", "209", "수영", "Suyeong", "부산광역시 수영구 수영로 지하 677", "6208"],
           ["2호선", "209", "광안", "Gwangan", "부산광역시 수영구 수영로 지하 576", "6209"]]
    std = [std_row("0208", "수영", "S2602", L2, 35.16578, 129.114842, "부산광역시 수영구 수영로 지하 677"),
           std_row("0209", "광안", "S2602", L2, 35.15700, 129.11300, "부산광역시 수영구 수영로 지하 576")]
    extracted = stations.extract(*station_sources(btc, std), CODES)
    rows = by_id(r for r in extracted.rows if r.scope != "extended")
    assert set(rows) == {"BTC-S2602-208", "BTC-S2602-209"}
    suyeong = rows["BTC-S2602-208"]
    assert (suyeong.station_no, suyeong.std_station_no, suyeong.coord_match) == ("209", "0208", "line_name_address")  # 원천 값 보존
    assert "중복" in suyeong.source_issue and "중복" in rows["BTC-S2602-209"].source_issue
    assert extracted.stats["btc_duplicate_station_no"] == 2


def test_unverifiable_station_keeps_null_coordinates(monkeypatch):
    monkeypatch.setattr(stations, "MIN_LINK_RATIO", 0.5)
    btc = [*BTC_ROWS, ["3호선", "399", "합성역", "Hapseong", "부산광역시 북구 합성로 1", "0"],
           ["1호선", "125", "동래", "X", "부산광역시 금정구 합성로 2", "0"]]
    rows = stations.extract(*station_sources(btc[:2] + btc[4:]), CODES).rows
    found = by_id(rows)
    assert found["BTC-S2603-399"].lat is None and found["BTC-S2603-399"].coord_status == "unverified"
    # 노선·번호·역명이 같아도 주소의 구·군이 다르면 연결하지 않는다.
    assert found["BTC-S2601-125"].coord_status == "unverified" and found["BTC-S2601-125"].lat is None


def test_low_link_ratio_is_not_applied():
    btc = [["3호선", str(300 + i), f"합성{i}", "", "부산광역시 북구 합성로", ""] for i in range(10)]
    with pytest.raises(CollectError) as caught:
        stations.extract(*station_sources(btc), CODES)
    assert caught.value.code == "COORD_LINK_LOW"


@pytest.mark.parametrize("content, code", [
    (btc_csv(BTC_ROWS, header=("호선", "역번호", "역명", "영문", "주소")), "SOURCE_FORMAT"),  # 필수 헤더 누락
    (b"\xff\xfe" + "호선,역번호".encode("utf-16-le"), "SOURCE_ENCODING"),  # UTF-16
    (b"\x80\x80\x80,\xff\xff", "SOURCE_ENCODING"),  # UTF-8·CP949 모두 아님
    (b"", "SOURCE_EMPTY"),
    ('호선,역번호,역명,영문,주소,전화번호\r\n1호선,"119,서면\r\n'.encode("cp949"), "SOURCE_FORMAT"),  # 닫히지 않은 따옴표
])
def test_bad_station_csv_is_rejected(content, code):
    with pytest.raises(CollectError) as caught:
        stations.extract(*station_sources(btc_bytes=content), CODES)
    assert caught.value.code == code


def test_utf8_and_cp949_give_same_result():
    a = stations.extract(*station_sources(btc_bytes=btc_csv(BTC_ROWS, "cp949")), CODES)
    b = stations.extract(*station_sources(btc_bytes=btc_csv(BTC_ROWS, "utf-8-sig")), CODES)
    assert a.rows == b.rows and (a.encoding, b.encoding) == ("cp949", "utf-8")


def test_exact_duplicates_and_optional_blanks_pass_but_any_bad_row_fails():
    ok = [*BTC_ROWS, BTC_ROWS[0]]
    ok[2] = [*ok[2][:3], "", ok[2][4], ""]  # 선택 항목(영문·전화번호)은 열이 있으면 빈 값 허용
    extracted = stations.extract(*station_sources(ok), CODES)
    assert extracted.stats["btc_exact_duplicates"] == 1 and extracted.stats["held"] == 0
    for bad, code in (
        ([*BTC_ROWS, ["1호선", "abc", "합성", "", "부산광역시 중구", ""]], "SOURCE_INVALID"),  # 역번호 형식
        ([*BTC_ROWS, ["1호선", "", "합성", "", "부산광역시 중구", ""]], "SOURCE_INVALID"),  # 필수 항목 빈 값
        ([*BTC_ROWS[:-1], BTC_ROWS[-1][:-1]], "SOURCE_PARTIAL"),  # 마지막 열 누락(구조 손상)
        ([*BTC_ROWS[:-1], [*BTC_ROWS[-1], "x"]], "SOURCE_PARTIAL"),  # 열 초과
        ([*BTC_ROWS, ["5호선", "501", "합성", "", "부산광역시 중구", ""]], "SOURCE_INVALID"),  # 알 수 없는 호선
    ):
        with pytest.raises(CollectError) as caught:
            stations.extract(*station_sources(bad), CODES)
        assert caught.value.code == code


def test_bad_or_hostile_xlsx_is_rejected():
    for content in (b"not a zip", make_xlsx([["역번호", "역사명"]])):
        with pytest.raises(CollectError) as caught:
            stations.extract(*station_sources(std_bytes=content), CODES)
        assert caught.value.code == "SOURCE_FORMAT"
    hostile = io.BytesIO()  # 엔티티 선언(XML 폭탄·외부 엔티티)은 파싱 전에 거부
    with zipfile.ZipFile(hostile, "w") as z:
        z.writestr("xl/workbook.xml", '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><workbook>&a;</workbook>')
    with pytest.raises(CollectError) as caught:
        stations.extract(*station_sources(std_bytes=hostile.getvalue()), CODES)
    assert caught.value.code == "SOURCE_FORMAT"


def test_std_coordinates_outside_region_are_invalid():
    bad = [r[:] for r in STD_ROWS]
    bad[0][9], bad[1][9] = "nan", "37.5"  # 숫자 아님·서울 좌표
    with pytest.raises(CollectError) as caught:
        stations.extract(*station_sources(std_rows=bad), CODES)
    assert caught.value.code == "STD_SOURCE_INVALID"


# ── 거리·좌표 ─────────────────────────────────────────────────────────────────────────────────

def test_haversine_distance_in_meters():
    assert straight_distance_m(0, 0, 0, 1) == pytest.approx(111_195.08, abs=0.1)  # 적도 경도 1도 = 2πR/360
    assert straight_distance_m(35.1, 129.0, 35.1, 129.0) == 0
    assert straight_distance_m(35.0, 129.0, 36.0, 129.0) == pytest.approx(111_195.08, abs=0.1)
    assert straight_distance_m(35.0, 129.0, 35.0, 130.0) == pytest.approx(111_195.08 * math.cos(math.radians(35.0)), rel=1e-3)


@pytest.mark.parametrize("lat, lng", [(float("nan"), 129.0), (35.0, float("inf")), (91, 129), (35, 181), ("35.1", 129.0), (True, 129.0), (None, 1)])
def test_invalid_coordinates_are_rejected(lat, lng):
    with pytest.raises(InvalidCoordinate):
        check_coordinate(lat, lng)


# ── DATA-03 DB ────────────────────────────────────────────────────────────────────────────────

def snapshot(conn, table):
    return [dict(r) for r in conn.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()]  # noqa: S608 (고정 표 이름)


def last_job(conn, dataset):
    return conn.execute("SELECT * FROM collection_jobs WHERE dataset = %s ORDER BY created_at DESC LIMIT 1", (dataset,)).fetchone()


def test_station_collection_saves_sources_files_and_is_idempotent(db_conn):
    first = stations.collect(db_conn, *station_sources(), now=NOW)
    assert first.stats["inserted"] == 8 and first.job["base_date"] == date(2026, 10, 31)
    sources = {r["id"]: r for r in db_conn.execute("SELECT * FROM data_sources WHERE id LIKE 'DATA-03%%'").fetchall()}
    assert sources["DATA-03"]["base_date"] == date(2026, 10, 31) and sources["DATA-03-STD"]["base_date"] == date(2026, 6, 30)
    files = db_conn.execute("SELECT * FROM public_data_files ORDER BY source_id").fetchall()
    assert [(f["source_id"], f["row_count"], f["encoding"]) for f in files] == [("DATA-03", 6, "cp949"), ("DATA-03-STD", 11, "xlsx")]
    assert files[0]["job_id"] == first.job["id"] and len(files[0]["sha256"]) == 64
    before = snapshot(db_conn, "subway_stations")

    again = stations.collect(db_conn, *station_sources(), now=NOW)
    assert (again.stats["inserted"], again.stats["updated"], again.stats["unchanged"], again.stats["deleted"]) == (0, 0, 8, 0)
    after = snapshot(db_conn, "subway_stations")
    assert [{k: v for k, v in r.items() if k != "collected_at"} for r in after] == [{k: v for k, v in r.items() if k != "collected_at"} for r in before]

    with pytest.raises(CollectError) as caught:  # 행 누락만으로 역을 지우지 않는다(전체 거부)
        stations.collect(db_conn, *station_sources([r for r in BTC_ROWS if r[2] != "시청"]), now=NOW)
    assert caught.value.code == "SOURCE_MISSING_EXISTING" and caught.value.stats["missing_existing"] == 1
    assert snapshot(db_conn, "subway_stations") == after
    added = stations.collect(db_conn, *station_sources([*BTC_ROWS, ["1호선", "130", "합성신역", "", "부산광역시 동래구 합성로", ""]],
                                                       [*STD_ROWS, std_row("0130", "합성신역", "S2601", L1, 35.21, 129.08, "부산광역시 동래구 합성로")]),
                             now=NOW)
    assert (added.stats["inserted"], added.stats["deleted"]) == (1, 0)  # 새 역 추가는 정상


@pytest.mark.parametrize("breaker", ["format", "db_error", "drop"])
def test_failed_station_collection_keeps_existing_data(db_conn, monkeypatch, breaker):
    real = station_sources(std_rows=[*STD_ROWS, *[std_row(f"9{i:03}", f"합성{i}", "S2603", "부산 도시철도 3호선", 35.2, 129.0 + i / 1000,
                                                           "부산광역시 북구 합성로") for i in range(20)]],
                           btc_rows=[*BTC_ROWS, *[["3호선", f"9{i:03}", f"합성{i}", "", "부산광역시 북구 합성로", ""] for i in range(20)]])
    stations.collect(db_conn, *real, now=NOW)
    before_rows, before_sources = snapshot(db_conn, "subway_stations"), snapshot(db_conn, "data_sources")
    before_files = len(snapshot(db_conn, "public_data_files"))
    if breaker == "format":
        args, code = station_sources(btc_bytes=b"\x80\x80"), "SOURCE_ENCODING"
    elif breaker == "drop":
        args, code = station_sources(), "SOURCE_MISSING_EXISTING"  # 저장 28역 중 20역이 파일에 없음
    else:
        args, code = real, "DB_ERROR"

        def broken(*a, **k):
            raise psycopg.errors.DiskFull("synthetic")

        monkeypatch.setattr(stations.PublicFileRepository, "record", broken)  # 역 교체 뒤, 같은 트랜잭션 안에서 실패
    with pytest.raises(CollectError) as caught:
        stations.collect(db_conn, *args, now=NOW)
    assert caught.value.code == code
    assert snapshot(db_conn, "subway_stations") == before_rows and snapshot(db_conn, "data_sources") == before_sources
    assert len(snapshot(db_conn, "public_data_files")) == before_files
    job = last_job(db_conn, "stations")
    assert (job["status"], job["failure_code"], job["kept_existing_data"]) == ("failed", code, True)


def test_nearest_station_distance_order_and_transfers(db_conn):
    stations.collect(db_conn, *station_sources(), now=NOW)
    repo = StationRepository(db_conn)
    near = repo.nearest(35.15775, 129.05900, limit=2)
    assert near[0]["name"] == "서면" and near[0]["lines"] == ["1호선", "2호선"] and near[0]["distance_kind"] == "straight_line"
    assert isinstance(near[0]["distance_m"], int) and near[0]["distance_m"] < 30
    assert near[1]["distance_m"] >= near[0]["distance_m"] and near[1]["transfer_group"] != near[0]["transfer_group"]
    split = repo.nearest(35.15775, 129.05900, limit=2, group_transfers=False)
    assert [r["line"] for r in split] == ["1호선", "2호선"] or [r["line"] for r in split] == ["2호선", "1호선"]
    assert all(r["scope"] != "extended" for r in repo.nearest(35.2047, 129.0773, limit=10))  # 기본은 부산교통공사만
    assert repo.nearest(35.2047, 129.0773, limit=1, scopes=("extended",))[0]["id"] == "KORAIL-I26K6-8005"
    with pytest.raises(InvalidCoordinate):
        repo.nearest(float("nan"), 129.0)
    with pytest.raises(ValueError):
        repo.nearest(35.1, 129.0, limit=0)
    assert repo.nearest(35.1, 129.0, max_distance_m=10) == []


def test_equal_distance_is_ordered_by_id_and_unverified_is_excluded(db_conn):
    db_conn.execute("""INSERT INTO subway_stations (id, name, line, lat, lng, source_id, scope, coord_status, coord_match, coord_source_id)
        VALUES ('Z-1', '합성동', '9호선', 35.0, 129.001, 'DATA-03', 'core', 'verified', 'same_source', 'DATA-03-STD'),
               ('A-1', '합성서', '9호선', 35.0, 128.999, 'DATA-03', 'core', 'verified', 'same_source', 'DATA-03-STD'),
               ('B-1', '미확인', '9호선', NULL, NULL, 'DATA-03', 'core', 'unverified', NULL, NULL)""")
    for _ in range(3):
        assert [r["id"] for r in StationRepository(db_conn).nearest(35.0, 129.0, limit=5)] == ["A-1", "Z-1"]


def test_unverified_state_is_enforced_by_db(db_conn):
    with pytest.raises(psycopg.errors.CheckViolation):
        db_conn.execute("""INSERT INTO subway_stations (id, name, line, lat, lng, source_id, coord_status)
                           VALUES ('x', 'x', 'x', 35.1, 129.0, 'DATA-03', 'unverified')""")
    with pytest.raises(psycopg.errors.CheckViolation):
        db_conn.execute("INSERT INTO subway_stations (id, name, line, lat, lng, source_id) VALUES ('y', 'y', 'y', 35.1, NULL, 'DATA-03')")


def test_concurrent_station_collection_is_rejected(db_conn, pg_schema):
    with psycopg.connect(pg_schema[1], autocommit=True) as other:
        other.execute("SELECT pg_advisory_lock(%s)", (stations._LOCK_ID,))
        with pytest.raises(CollectError) as caught:
            stations.collect(db_conn, *station_sources(), now=NOW)
    assert caught.value.code == "ALREADY_RUNNING"


# ── DATA-04 ───────────────────────────────────────────────────────────────────────────────────

def waste_row(sigungu="해운대구", area="우동", target="우1동 전역", **over) -> dict:
    row = dict.fromkeys((*waste.REQUIRED, "제공기관코드", "제공기관명"), "")
    row.update({
        "시도명": "부산광역시", "시군구명": sigungu, "관리구역명": area, "관리구역대상지역명": target, "배출장소유형": "문전수거",
        "배출장소": "집 앞", "생활쓰레기배출방법": "종량제 봉투에 담아 배출", "음식물쓰레기배출방법": "전용 용기",
        "재활용품배출방법": "투명 봉투에 품목별로", "생활쓰레기배출요일": "일,화,목", "음식물쓰레기배출요일": "매일",
        "재활용품배출요일": "수", "생활쓰레기배출시작시각": "20:00", "생활쓰레기배출종료시각": "24:00",
        "음식물쓰레기배출시작시각": "1900", "음식물쓰레기배출종료시각": "03:00", "재활용품배출시작시각": "18시",
        "재활용품배출종료시각": "", "미수거일": "토요일, 명절 당일", "관리부서명": f"{sigungu} 자원순환과",
        "관리부서전화번호": "051-000-0000", "데이터기준일자": "2025-11-01", "제공기관코드": "3330000",
        "제공기관명": f"부산광역시 {sigungu}",
    })
    for key, value in over.items():
        row[waste.F.get(key) or waste.OPTIONAL[key][0]] = value
    return row


def waste_csv(rows: list[dict], encoding="cp949", extra_col=True) -> bytes:
    header = [*waste.REQUIRED, "제공기관코드", "제공기관명", *(["개방서비스아이디"] if extra_col else [])]
    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(header)
    for r in rows:
        w.writerow([r.get(h, "x") for h in header])
    return buf.getvalue().encode(encoding)


def waste_source(rows, **kw):
    content = waste_csv(rows, **kw)
    return SourceFile("DATA-04", waste.PROVIDER_PAGE, "waste_20251127.csv", public_files.sha256(content), len(content), NOW,
                      date(2025, 11, 27)), content


SEOUL = waste_row(sido="서울특별시", sigungu="중구", provider_name="서울특별시 중구")


def test_waste_filters_busan_and_keeps_zones_separate():
    rows = [waste_row(), waste_row(area="좌동", target="좌1동"), waste_row(target="우2동 전역"), waste_row("수영구", "광안동"), SEOUL]
    extracted = waste.extract(waste_csv(rows), CODES)
    assert extracted.stats["total"] == 5 and extracted.stats["busan"] == 4 and extracted.stats["zones"] == 4
    assert extracted.by_district == {"해운대구": 3, "수영구": 1}
    assert len({r.zone_key for r in extracted.rows}) == 4 and len(extracted.rows) == 12  # 관리구역 4 × 생활·음식물·재활용
    assert set(extracted.missing_districts) == set(DISTRICTS) - {"해운대구", "수영구"}


def test_waste_days_times_and_exceptions_are_preserved():
    row = waste_row(general_days="월,수,금(공휴일 제외)", food_days="일~목", recyclable_days="격주 수요일")
    rules = {r.waste_type: r for r in waste.extract(waste_csv([row]), CODES).rows}
    general, food, recyclable = rules["general"], rules["food"], rules["recyclable"]
    assert (general.days, general.days_parsed, general.days_raw) == ([], False, "월,수,금(공휴일 제외)")  # 예외가 있으면 원문만
    assert (food.days, food.days_parsed) == (["mon", "tue", "wed", "thu", "sun"], True)
    assert (recyclable.days, recyclable.days_raw) == ([], "격주 수요일")
    assert (general.start_time, general.end_time, general.end_time_raw) == (time(20, 0), None, "24:00")  # 24:00은 원문만
    assert (food.start_time, food.end_time) == (time(19, 0), time(3, 0))  # 자정을 넘는 시간대
    assert recyclable.start_time == time(18, 0) and recyclable.end_time_raw is None
    assert general.uncollected_days == "토요일, 명절 당일"  # 미수거일은 배출요일과 따로 원문 보존
    assert general.method == "종량제 봉투에 담아 배출" and general.base_date == date(2025, 11, 1)


@pytest.mark.parametrize("raw, days, parsed", [
    ("월,수,금", ["mon", "wed", "fri"], True), ("월+수+금", ["mon", "wed", "fri"], True), ("월요일 수요일", ["mon", "wed"], True),
    ("월요일, 수요일", ["mon", "wed"], True), ("월~금", ["mon", "tue", "wed", "thu", "fri"], True), ("매일", ["mon", "tue", "wed", "thu", "fri", "sat", "sun"], True),
    ("월화수", ["mon", "tue", "wed"], True), ("월,월", [], False), ("수거일 전날", [], False), ("", [], False), ("월~월", [], False),
])
def test_day_parsing_is_conservative(raw, days, parsed):
    assert waste.parse_days(raw) == (days, parsed)


@pytest.mark.parametrize("raw, value", [("06:00", time(6)), ("0600", time(6)), ("6:00", time(6)), ("06:00:00", time(6)), ("6시30분", time(6, 30)),
                                        ("24:00", None), ("25:00", None), ("06:60", None), ("새벽", None), ("", None)])
def test_time_parsing(raw, value):
    assert waste.parse_time(raw) == value


def test_temporary_bulk_place_is_not_borrowed():
    rows = waste.extract(waste_csv([waste_row(bulk_method="사전 신고 후 배출", bulk_place="")]), CODES).rows
    bulk = next(r for r in rows if r.waste_type == "temporary_bulk")
    assert bulk.method == "사전 신고 후 배출" and bulk.place is None and bulk.days == [] and bulk.days_raw is None


def test_waste_exact_duplicates_merge_but_conflicts_and_mismatch_fail():
    fillers = [waste_row(area=f"합성구역{i}") for i in range(30)]
    extracted = waste.extract(waste_csv([waste_row(), waste_row(), *fillers]), CODES)
    assert extracted.stats["duplicates"] == 1 and extracted.stats["held"] == 0  # 완전히 같은 행은 하나만
    for bad, code in (
        ([waste_row(area="좌동"), waste_row(area="좌동", general_days="월")], "SOURCE_INVALID"),  # 같은 관리구역, 다른 내용
        ([waste_row(area="송정동", provider_name="부산광역시 수영구")], "SOURCE_INVALID"),  # 제공기관 구·군 불일치
        ([waste_row(sigungu="강서구", area="대저", provider_name="부산광역시 서구")], "SOURCE_INVALID"),  # '서구'⊂'강서구' 오판 없음
        ([waste_row(area="")], "SOURCE_INVALID"),  # 관리구역명 누락
        ([waste_row(sido="")], "SOURCE_INVALID"),  # 시도명 누락은 '부산 밖'이 아니다
    ):
        with pytest.raises(CollectError) as caught:
            waste.extract(waste_csv([*bad, *fillers]), CODES)  # 정상 행이 많아도 허용 오차 없음
        assert caught.value.code == code


@pytest.mark.parametrize("content, code", [
    (waste_csv([waste_row()]).replace("관리구역명".encode("cp949"), "관리구역".encode("cp949")), "SOURCE_FORMAT"),  # 필수 헤더 누락
    ("시도명,시군구명\r\n부산광역시,중구\r\n".encode("utf-8"), "SOURCE_FORMAT"),
    (b"\x80\x80\x80", "SOURCE_ENCODING"),
    (waste_csv([SEOUL]), "SOURCE_NO_BUSAN"),
    (waste_csv([waste_row(sigungu="해운대")] * 5 + [waste_row()]), "SOURCE_INVALID"),  # 구·군 이름 불명이 기준 초과
])
def test_bad_waste_files_are_rejected(content, code):
    with pytest.raises(CollectError) as caught:
        waste.extract(content, CODES)
    assert caught.value.code == code


def test_waste_utf8_bom_and_header_spacing():
    content = waste_csv([waste_row()], encoding="utf-8-sig").replace("관리구역명".encode(), " 관리구역 명".encode(), 1)
    extracted = waste.extract(content, CODES)
    assert extracted.encoding == "utf-8" and extracted.stats["zones"] == 1


def test_waste_collection_query_idempotency_and_missing_district(db_conn):
    rows = [waste_row(), waste_row(area="좌동", target="좌1동"), waste_row("수영구", "광안동")]
    first = waste.collect(db_conn, waste_source(rows), now=NOW)
    assert first.stats["inserted"] == 9 and first.job["base_date"] == date(2025, 11, 27)
    repo = WasteRuleRepository(db_conn)
    result = repo.for_district("해운대구")
    assert result["available"] and [z["managementArea"] for z in result["zones"]] == ["우동", "좌동"]
    assert [r["wasteType"] for r in result["zones"][0]["rules"]] == ["general", "food", "recyclable"]
    assert result["zones"][0]["rules"][0]["daysRaw"] == "일,화,목" and result["zones"][0]["rules"][0]["days"] == ["tue", "thu", "sun"]
    assert result["source"]["url"].startswith("https://www.data.go.kr/")
    assert [z["managementArea"] for z in repo.for_district("26350", "food", area="좌1동")["zones"]] == ["좌동"]
    missing = repo.for_district("기장군")
    assert (missing["available"], missing["zones"], missing["source"]) == (False, [], None)  # 다른 지역 규칙으로 대신하지 않음
    coverage = {r["name"]: r for r in repo.coverage()}
    assert len(coverage) == 16 and coverage["해운대구"]["zones"] == 2 and coverage["기장군"]["rules"] == 0
    with pytest.raises(ValueError):
        repo.for_district("서울 중구")
    with pytest.raises(ValueError):
        repo.for_district("해운대구", "bulky-x")
    before = snapshot(db_conn, "waste_disposal_rules")

    again = waste.collect(db_conn, waste_source(rows), now=NOW)
    assert (again.stats["inserted"], again.stats["updated"], again.stats["unchanged"], again.stats["deleted"]) == (0, 0, 9, 0)
    assert [{k: v for k, v in r.items() if k != "collected_at"} for r in snapshot(db_conn, "waste_disposal_rules")] == \
        [{k: v for k, v in r.items() if k != "collected_at"} for r in before]
    changed = waste.collect(db_conn, waste_source([rows[0], rows[1], waste_row("수영구", "광안동", food_days="월")]), now=NOW)
    assert (changed.stats["updated"], changed.stats["deleted"]) == (1, 0)
    with pytest.raises(CollectError) as caught:  # 관리구역(좌동) 누락은 삭제가 아니라 거부
        waste.collect(db_conn, waste_source([rows[0], rows[2]]), now=NOW)
    assert caught.value.code == "SOURCE_MISSING_EXISTING" and repo.count("DATA-04") == 9


@pytest.mark.parametrize("breaker", ["no_busan", "db_error"])
def test_failed_waste_collection_keeps_existing_rules(db_conn, monkeypatch, breaker):
    waste.collect(db_conn, waste_source([waste_row(), waste_row("수영구", "광안동")]), now=NOW)
    before, before_src = snapshot(db_conn, "waste_disposal_rules"), snapshot(db_conn, "data_sources")
    source, code = waste_source([SEOUL]), "SOURCE_NO_BUSAN"
    if breaker == "db_error":
        source, code = waste_source([waste_row(general_days="월"), waste_row("수영구", "광안동")]), "DB_ERROR"

        def broken(*a, **k):
            raise psycopg.errors.DiskFull("synthetic")

        monkeypatch.setattr(waste.PublicFileRepository, "record", broken)
    with pytest.raises(CollectError) as caught:
        waste.collect(db_conn, source, now=NOW)
    assert caught.value.code == code
    assert snapshot(db_conn, "waste_disposal_rules") == before and snapshot(db_conn, "data_sources") == before_src
    job = last_job(db_conn, "waste")
    assert (job["status"], job["kept_existing_data"]) == ("failed", True)


# ── 데이터 출처 API ───────────────────────────────────────────────────────────────────────────

def test_data_sources_show_station_and_waste_state(db_conn, pg_schema):
    with TestClient(create_app(make_settings(database_url=pg_schema[1]))) as api:
        before = {s["id"]: s for s in api.get("/api/data-sources").json()["items"]}
        assert before["DATA-03-STD"]["url"] == "https://www.data.go.kr/data/15013205/standard.do"
        assert before["DATA-03"]["baseDate"] is None and "미수집" in before["DATA-03"]["updateCycle"]
        stations.collect(db_conn, *station_sources(), now=NOW)
        with pytest.raises(CollectError):
            waste.collect(db_conn, waste_source([SEOUL]), now=NOW)
        after = {s["id"]: s for s in api.get("/api/data-sources").json()["items"]}
    assert after["DATA-03"]["baseDate"] == "2026-10-31" and after["DATA-03-STD"]["baseDate"] == "2026-06-30"
    assert "최근 수집" in after["DATA-03"]["updateCycle"] and "이용허락범위 제한 없음" in after["DATA-03"]["usageTerms"]
    assert after["DATA-04"]["baseDate"] is None and after["DATA-04"]["updateCycle"].endswith("최근 수집 시도 실패")
    assert after["DATA-01"] == before["DATA-01"] and after["DATA-02"] == before["DATA-02"]


# ── 공개 파일 내려받기(가짜 응답, 외부 호출 없음) ─────────────────────────────────────────────

class FakeResponse:
    def __init__(self, body: bytes, headers: dict):
        self._body, self.headers = body, headers

    def read(self, n=-1):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_portal_download_flow_and_access_denied():
    import json
    import urllib.error
    from email.message import Message

    calls = []
    head = Message()
    head["Content-Disposition"] = 'attachment; filename="' + "부산교통공사_도시철도 역명정보_20261031.csv".encode().decode("latin-1") + '"'

    def opener(request, timeout):
        calls.append((request.get_method(), request.full_url))
        if "selectFileDataDownload" in request.full_url:
            return FakeResponse(json.dumps({"status": True, "atchFileId": "FILE_000000007769836", "fileDetailSn": 1,
                                            "dataSetFileDetailInfo": {"dataNm": "x", "stdrDe": "10/31/2026"}}).encode(), Message())
        return FakeResponse(b"csv-bytes", head)

    found, content = public_files.download_portal_file("DATA-03", "3077187", "uddi:x", opener=opener, now=lambda: NOW)
    assert content == b"csv-bytes" and found.file_name == "부산교통공사_도시철도 역명정보_20261031.csv"
    assert found.source_base_date == date(2026, 10, 31) and found.sha256 == public_files.sha256(b"csv-bytes")
    assert [m for m, _ in calls] == ["POST", "GET"] and "atchFileId=FILE_000000007769836" in calls[1][1]

    def forbidden(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 403, "Forbidden", Message(), None)

    with pytest.raises(CollectError) as caught:
        public_files.download_url("DATA-04", waste.PROVIDER_PAGE, opener=forbidden)
    assert caught.value.code == "SOURCE_ACCESS_DENIED"
    with pytest.raises(CollectError) as caught:  # 첨부가 아닌 화면(로그인·제한 안내)은 원천 파일로 받지 않는다
        public_files.download_url("DATA-04", waste.PROVIDER_PAGE, opener=lambda r, t: FakeResponse(b"<html>", Message()))
    assert caught.value.code == "SOURCE_ACCESS_DENIED"


def test_manifest_detects_changed_file(tmp_path):
    (b, bc), (s, sc) = station_sources()
    target = public_files.save("stations", [(b, bc), (s, sc)], root=tmp_path)
    assert {m.source_id for m, _ in public_files.load_manifest(target)} == {"DATA-03", "DATA-03-STD"}
    (target / b.file_name).write_bytes(bc + b"x")
    with pytest.raises(CollectError) as caught:
        public_files.load_manifest(target)
    assert caught.value.code == "SOURCE_CHANGED"


# ── 실제 공식 파일(있을 때만) ──────────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def real_station_files():
    directory = public_files.latest_dir("stations")
    if directory is None:
        pytest.skip("data/raw/stations에 공식 파일이 없습니다(python -m app.cli fetch stations).")
    files = {m.source_id: (m, c) for m, c in public_files.load_manifest(directory)}
    return files["DATA-03"], files["DATA-03-STD"]


def test_real_station_files_parse(real_station_files):
    extracted = stations.extract(*real_station_files, CODES)
    s = extracted.stats
    assert (s["btc_total"], s["btc_scope_core"], s["btc_scope_adjacent"], s["btc_verified"], s["held"]) == (114, 109, 5, 114, 0)
    assert (s["extended_KORAIL"], s["extended_BGL"]) == (17, 9) and s["valid"] == 140
    rows = by_id(extracted.rows)
    assert rows["BTC-S2602-208"].name == "수영" and rows["BTC-S2602-208"].station_no == "209"  # 원천 역번호 중복 사례
    assert rows["BTC-S2602-209"].name == "광안"
    assert all(r.district_code for r in extracted.rows if r.scope != "adjacent")
    groups = {r.transfer_group for r in extracted.rows if r.name in ("서면", "연산", "수영", "덕천", "미남")}
    assert None not in groups and len(groups) == 5
    assert rows["KORAIL-I26K6-8005"].transfer_group is None  # 동해선 동래역 ≠ 1·4호선 동래


def test_real_busan_nearest_station(db_conn, real_station_files):
    stations.collect(db_conn, *real_station_files, now=NOW)
    repo = StationRepository(db_conn)
    seomyeon = repo.nearest(35.1578, 129.0592, limit=1)[0]  # 서면역 1호선 표준데이터 좌표 부근
    assert seomyeon["name"] == "서면" and seomyeon["lines"] == ["1호선", "2호선"] and seomyeon["distance_m"] < 20
    haeundae = repo.nearest(35.1631, 129.1586, limit=3)
    assert haeundae[0]["name"] == "해운대" and [r["distance_m"] for r in haeundae] == sorted(r["distance_m"] for r in haeundae)
    gijang = repo.nearest(35.2446, 129.2189, limit=1, scopes=("core", "adjacent", "extended"))[0]
    assert gijang["name"] == "기장역" and gijang["operator"] == "KORAIL"
    assert len(repo.list_all()) == 140


@pytest.fixture(scope="module")
def real_waste_file():
    files = sorted((public_files.RAW_ROOT / "waste").glob("*.csv")) if (public_files.RAW_ROOT / "waste").exists() else []
    if not files:
        pytest.skip("DATA-04 공식 CSV가 없습니다(data/raw/waste).")
    content = files[-1].read_bytes()
    return SourceFile("DATA-04", waste.PROVIDER_PAGE, files[-1].name, public_files.sha256(content), len(content), NOW, None), content


def test_real_waste_file_parses_all_busan_districts(real_waste_file):
    extracted = waste.extract(real_waste_file[1], CODES)
    s = extracted.stats
    assert extracted.encoding == "cp949" and (s["total"], s["busan"], s["held"], s["zones"], s["rules"]) == (32, 32, 0, 32, 128)
    assert extracted.missing_districts == [] and len(extracted.by_district) == 16
    assert extracted.by_district["기장군"] == 4 and extracted.by_district["영도구"] == 4 and extracted.by_district["해운대구"] == 1
    assert s.get("days_unparsed", 0) == 0 and s.get("time_unparsed", 0) == 0
    assert extracted.max_row_date == date(2026, 5, 21)
    assert len({r.source_record_id for r in extracted.rows}) == 32  # 관리번호 32개 모두 보존
    gijang = [r for r in extracted.rows if r.sigungu_name == "기장군" and r.waste_type == "general" and r.management_area == "2구역"]
    # 같은 '2구역'이라도 문전수거와 기타(타종수거)는 다른 관리구역 규칙이다.
    assert sorted(r.place_type for r in gijang) == ["기타", "문전수거"] and len({r.zone_key for r in gijang}) == 2
    assert {r.days_raw for r in gijang} == {"일+화+목", "목+화+일"} and {tuple(r.days) for r in gijang} == {("tue", "thu", "sun")}


def test_real_waste_collection_query_and_idempotency(db_conn, real_waste_file):
    first = waste.collect(db_conn, real_waste_file, now=NOW)
    assert first.stats["inserted"] == 128 and first.job["base_date"] == date(2026, 5, 21)
    again = waste.collect(db_conn, real_waste_file, now=NOW)
    assert (again.stats["inserted"], again.stats["updated"], again.stats["unchanged"], again.stats["deleted"]) == (0, 0, 128, 0)
    repo = WasteRuleRepository(db_conn)
    assert all(r["zones"] > 0 for r in repo.coverage())
    seo = repo.for_district("서구", "food")
    assert [z["managementArea"] for z in seo["zones"]] == ["1구역", "2구역"]
    rule = seo["zones"][0]["rules"][0]
    assert (rule["daysRaw"], rule["days"], rule["startTime"], rule["endTime"]) == ("일+화+목", ["tue", "thu", "sun"], time(17), time(22))
    assert seo["zones"][0]["uncollectedDays"] == "금+토" and seo["zones"][0]["departmentPhone"] == "051-240-4432"
    buk = repo.for_district("북구")["zones"][0]
    assert buk["uncollectedDays"] == "설명절+추석명절+매주 금,토요일"  # 예외 문구 원문 그대로
    assert [z["managementArea"] for z in repo.for_district("사하구", area="장림1동")["zones"]] == ["3구역"]
    assert repo.for_district("사하구", area="장림")["zones"] == []  # 부분 문자열로 고르지 않는다
    with pytest.raises(CollectError):
        waste.collect(db_conn, waste_source([SEOUL]), now=NOW)
    assert repo.count("DATA-04") == 128


def localdata_csv(rows: list[dict]) -> bytes:
    """실제 지방행정 인허가 데이터 개방 CSV 형식(제공기관명 없음, 개방자치단체코드·관리번호·데이터갱신구분)."""
    header = ["개방자치단체코드", "관리번호", *waste.REQUIRED, "데이터갱신구분", "데이터갱신시점", "최종수정시점"]
    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(header)
    for r in rows:
        w.writerow([r.get(h, "") for h in header])
    return buf.getvalue().encode("cp949")


def local_row(area="우동", rid="R1", kind="I", code="3330000", **over) -> dict:
    return {**waste_row(area=area, **over), "개방자치단체코드": code, "관리번호": rid, "데이터갱신구분": kind,
            "최종수정시점": "2026-05-18 10:00:00"}


def test_localdata_format_codes_deleted_rows_and_record_ids():
    rows = [local_row(kind="U"), local_row("삭제구역", "R2", "D"), *[local_row(f"합성{i}", f"F{i}") for i in range(5)],
            {**local_row("서울", "S1", code="3000000"), "시도명": "서울특별시", "시군구명": "종로구"}]  # 정상 부산 밖 행
    extracted = waste.extract(localdata_csv(rows), CODES)
    areas = {r.management_area for r in extracted.rows}
    assert "우동" in areas and "삭제구역" not in areas and "서울" not in areas
    assert extracted.stats["deleted_in_source"] == 1 and extracted.deleted_ids == [("R2", "26350")] and extracted.stats["busan"] == 7
    first = next(r for r in extracted.rows if r.management_area == "우동")
    assert (first.provider_code, first.provider_name, first.source_record_id) == ("3330000", None, "R1")
    assert first.source_modified_at == datetime(2026, 5, 18, 10, 0)


@pytest.mark.parametrize("bad, code", [
    ([local_row(code="3380000")], "REGION_CODE_MISMATCH"),  # 해운대구 행에 수영구 코드
    ([local_row(code="")], "REGION_CODE_MISMATCH"),  # 코드 누락
    ([{**local_row("서울", "S1", code="3330000"), "시도명": "서울특별시"}], "REGION_CODE_MISMATCH"),  # 부산 코드인데 시도가 다름
    ([local_row("삭제", "R9", "D", code="3380000")], "REGION_CODE_MISMATCH"),  # D 행도 같은 검증
    ([local_row(rid="")], "SOURCE_INVALID"),  # 관리번호 누락
    ([local_row(rid="R 1")], "SOURCE_INVALID"),  # 관리번호 형식
    ([local_row(kind="X")], "SOURCE_INVALID"),  # 알 수 없는 갱신구분
    ([local_row("A", "DUP"), local_row("B", "DUP")], "RECORD_ID_CONFLICT"),  # 다른 관리구역에 같은 관리번호
    ([local_row("A", "R7"), local_row("A-삭제", "R7", "D")], "RECORD_ID_CONFLICT"),  # 같은 관리번호가 삭제와 신규에
    ([local_row("A", "R7"), local_row("A", "R8")], "SOURCE_INVALID"),  # 같은 관리구역에 관리번호 2개
])
def test_localdata_validation_failures(bad, code):
    good = [local_row(f"합성{i}", f"F{i}") for i in range(10)]
    with pytest.raises(CollectError) as caught:
        waste.extract(localdata_csv([*good, *bad]), CODES)
    assert caught.value.code == code


def test_same_rows_again_are_not_an_id_conflict(db_conn):
    rows = [local_row(f"합성{i}", f"F{i}") for i in range(3)]
    src = (SourceFile("DATA-04", waste.PROVIDER_PAGE, "x.csv", "0" * 64, 1, NOW, None), localdata_csv([*rows, rows[0]]))
    assert waste.collect(db_conn, src, now=NOW).stats["inserted"] == 9
    assert waste.collect(db_conn, src, now=NOW).stats["unchanged"] == 9


def _local_src(rows):
    return SourceFile("DATA-04", waste.PROVIDER_PAGE, "x.csv", "0" * 64, 1, NOW, None), localdata_csv(rows)


def test_missing_rows_never_delete_only_verified_d_does(db_conn):
    three = [local_row("A", "R1"), local_row("B", "R2"), local_row("C", "R3")]
    waste.collect(db_conn, _local_src(three), now=NOW)
    repo = WasteRuleRepository(db_conn)
    before = _hash(db_conn, "waste_disposal_rules")
    for rows in ([three[0], three[1]],  # 관리구역 누락
                 [three[0], three[1], {**three[2], "일시적다량폐기물배출방법": ""}],  # 해당 없음(합성 행엔 원래 없음) → 정상
                 ):
        try:
            waste.collect(db_conn, _local_src(rows), now=NOW)
        except CollectError as exc:
            assert exc.code == "SOURCE_MISSING_EXISTING"
    assert _hash(db_conn, "waste_disposal_rules") == before
    with_bulk = [*three[:2], local_row("C", "R3", bulk_method="신고 후 배출")]
    waste.collect(db_conn, _local_src(with_bulk), now=NOW)
    with pytest.raises(CollectError) as caught:  # 저장된 종류(일시적 다량폐기물)만 비어도 거부
        waste.collect(db_conn, _local_src(three), now=NOW)
    assert caught.value.code == "SOURCE_MISSING_EXISTING" and repo.count("DATA-04") == 10
    ok = waste.collect(db_conn, _local_src([*with_bulk[:2], local_row("C", "R3", "D")]), now=NOW)  # 명시적 D
    assert ok.stats["deleted"] == 4 and {z["managementArea"] for z in repo.for_district("해운대구")["zones"]} == {"A", "B"}


def test_incremental_keeps_missing_and_blank_types_and_checks_d_region(db_conn):
    waste.collect(db_conn, _local_src([local_row("A", "R1", bulk_method="신고 후 배출"), local_row("B", "R2"), local_row("C", "R3")]), now=NOW)
    repo = WasteRuleRepository(db_conn)
    inc = waste.collect(db_conn, _local_src([local_row("A", "R1"), local_row("D", "R4")]), now=NOW, mode="incremental")
    assert (inc.stats["inserted"], inc.stats["deleted"]) == (3, 0)  # A의 비어 있는 다량폐기물은 유지, B·C도 유지
    assert repo.count("DATA-04") == 13
    with pytest.raises(CollectError) as caught:  # 수영구 행에 해운대구 관리번호 D
        waste.collect(db_conn, _local_src([{**local_row("X", "R2", "D", code="3380000", sigungu="수영구"), "제공기관명": "부산광역시 수영구"}]),
                      now=NOW, mode="incremental")
    assert caught.value.code == "DELETE_REGION_MISMATCH" and repo.count("DATA-04") == 13
    deleted = waste.collect(db_conn, _local_src([local_row("B", "R2", "D")]), now=NOW, mode="incremental")
    assert deleted.stats["deleted"] == 3 and repo.count("DATA-04") == 10
    moved = waste.collect(db_conn, _local_src([local_row("A2", "R1")]), now=NOW, mode="incremental")  # 같은 관리번호 구역 이름 변경
    assert moved.stats["deleted"] == 0 and {z["managementArea"] for z in repo.for_district("해운대구")["zones"]} == {"A2", "C", "D"}
    with pytest.raises(CollectError) as caught:  # 이미 R3의 관리구역(C)을 다른 관리번호로
        waste.collect(db_conn, _local_src([local_row("C", "R9")]), now=NOW, mode="incremental")
    assert caught.value.code == "RECORD_ID_CONFLICT" and repo.count("DATA-04") == 10


def test_source_base_date_is_from_stored_rules(db_conn):
    waste.collect(db_conn, _local_src([local_row("A", "R1", base_date="2026-05-21"), local_row("B", "R2", base_date="2024-01-01")]), now=NOW)
    source = lambda: db_conn.execute("SELECT base_date FROM data_sources WHERE id = 'DATA-04'").fetchone()["base_date"]  # noqa: E731
    assert source() == date(2026, 5, 21)
    job = waste.collect(db_conn, _local_src([local_row("B", "R2", base_date="2021-10-25")]), now=NOW, mode="incremental").job
    assert job["base_date"] == date(2021, 10, 25) and source() == date(2026, 5, 21)  # 입력 파일 기준일 ≠ 저장 데이터 기준일
    zones = {z["managementArea"]: z["baseDate"] for z in WasteRuleRepository(db_conn).for_district("해운대구")["zones"]}
    assert zones == {"A": date(2026, 5, 21), "B": date(2021, 10, 25)}  # 관리구역별 원래 기준일
    with pytest.raises(CollectError):
        waste.collect(db_conn, _local_src([local_row("B", "R2", code="3380000")]), now=NOW)
    assert source() == date(2026, 5, 21)


def test_cli_refuses_incremental(capsys):
    from app.cli import main

    assert main(["collect", "waste", "--file", "x.csv", "--downloaded-at", "2026-11-28T10:00:00+09:00", "--mode", "incremental"]) == 2
    assert "incremental" in capsys.readouterr().err


def test_record_id_unique_in_db(db_conn):
    waste.collect(db_conn, (SourceFile("DATA-04", waste.PROVIDER_PAGE, "x.csv", "0" * 64, 1, NOW, None),
                            localdata_csv([local_row("A", "R1")])), now=NOW)
    with pytest.raises(psycopg.errors.UniqueViolation):
        db_conn.execute("""INSERT INTO waste_disposal_rules (district_code, management_area, waste_type, source_id, zone_key, source_record_id)
                           VALUES ('26350', '다른', 'general', 'DATA-04', %s, 'R1')""", ("f" * 64,))


# ── 유형별 배출장소·적용 지역 ───────────────────────────────────────────────────────────────────

def test_place_is_per_waste_type_and_same_for_all_or_single_type(db_conn):
    row = waste_row(bulk_method="신고 후 배출", bulk_place="차량 진입 가능한 곳", place="집 앞")
    waste.collect(db_conn, waste_source([row]), now=NOW)
    repo = WasteRuleRepository(db_conn)
    zone = repo.for_district("해운대구")["zones"][0]
    places = {r["wasteType"]: r["place"] for r in zone["rules"]}
    assert zone["place"] == "집 앞" and places == {"general": "집 앞", "food": "집 앞", "recyclable": "집 앞", "temporary_bulk": "차량 진입 가능한 곳"}
    only = repo.for_district("해운대구", "temporary_bulk")["zones"][0]
    assert only["place"] == "집 앞" and only["rules"] == [r for r in zone["rules"] if r["wasteType"] == "temporary_bulk"]
    waste.collect(db_conn, waste_source([waste_row(bulk_method="신고 후 배출", bulk_place="")]), now=NOW)
    assert repo.for_district("해운대구", "temporary_bulk")["zones"][0]["rules"][0]["place"] is None  # 채우지 않음


@pytest.mark.parametrize("query, area, target, expected", [
    ("동부리", "1구역", "기장읍(동부리, 서부리), 철마면(와여리)", "applies"),
    ("동부리", "1구역", "기장읍(동부리, 서부리), 철마면(와여리) 제외 (타종수거)", "excluded"),
    ("부리", "1구역", "기장읍(동부리, 서부리)", None),  # 부분 문자열은 일치가 아니다
    ("청학2동", "B권역", "일반주택B구역 내 공동주택※ 제외 : 청학2동 공동주택, 동삼1동 8개 공동주택", "uncertain"),
    ("청학2동", "A구역", "일반주택 A구역 내 공동주택+청학2동 공동주택+동삼1동", "uncertain"),  # 공동주택 조건
    ("동삼1동", "A구역", "공동주택+동삼1동 8개 공동주택(조양비치, 함지그린)", "uncertain"),
    ("대연1동", "1권역", "대연1동+대연4동+문현동", "applies"),
    ("용호동", "2권역", "대연3동+용호동(LG메트로1단지 제외)+용당동", "uncertain"),  # 동 안의 일부 제외
    ("LG메트로1단지", "2권역", "대연3동+용호동(LG메트로1단지 제외)+용당동", "excluded"),
    ("대연3동", "2권역", "대연3동+용호동(LG메트로1단지 제외)+용당동", "applies"),
    ("부곡4동", "2권역", "부곡1,4동+장전동", "uncertain"),  # 줄여 쓴 표기
    ("보수동", "1구역", "동광,보수,부평,영주1,영주2동", "uncertain"),
    ("해운대구", "해운대구", "해운대구", "applies"),
    ("우동", "1구역", "중동+좌동", None),
    # 범위를 확정할 수 없는 문구는 applies가 아니다(독립 재현 4종)
    ("기장읍", "1구역", "기장읍(동부리, 서부리, 대라리), 철마면(와여리, 장전리)", "uncertain"),  # 특정 리로 제한
    ("동부리", "1구역", "기장읍(동부리, 서부리, 대라리), 철마면(와여리, 장전리)", "applies"),  # 목록에 명시된 리
    ("초량동", "부산 동구", "초량동 일부", "uncertain"),
    ("초량동", "부산 동구", "초량동 101번지 한정", "uncertain"),
    ("초량동", "부산 동구", "초량동 학교만", "uncertain"),
    ("초량동", "부산 동구", "초량동, 수정동, 범일동, 좌천동", "applies"),  # 명확한 목록은 유지
    ("동대신동", "1구역", "동대신동+서대신동+부민(부용)동+아미동", "applies"),  # 옛 이름 병기
    ("수영동", "수영구", "남천1,2동+광안1,2,3,4동+수영동+민락동", "applies"),
    ("광안2동", "수영구", "남천1,2동+광안1,2,3,4동+수영동+민락동", "uncertain"),  # 줄임 표기는 기존대로
    ("초량동", "부산 동구", "초량동(일부, 수정동", "uncertain"),  # 괄호 불일치
    ("좌천리", "2구역", "장안읍(좌천리, 기룡리), 정관읍(방곡리, 정관지방산업단지)", "uncertain"),  # 해석 못 한 원소
    ("장림1동", "2구역", "괴정4동, 당리동, 신평1동, 장림2동, 다대 1~2동", None),  # 다른 번호의 동은 일치 아님
    ("다대1동", "2구역", "괴정4동, 당리동, 신평1동, 장림2동, 다대 1~2동", "uncertain"),  # 범위 표기
])
def test_area_applicability(query, area, target, expected):
    from app.waste_areas import classify

    assert classify(query, area, target)[0] == expected


def test_real_places_match_source_and_exclusions(db_conn, real_waste_file):
    from app.collectors.public_files import decode_text

    waste.collect(db_conn, real_waste_file, now=NOW)
    repo = WasteRuleRepository(db_conn)
    text, _ = decode_text(real_waste_file[1])
    source = list(csv.DictReader(io.StringIO(text, newline="")))
    differ = checked = 0
    for r in source:
        zones = [z for z in repo.for_district(r["시군구명"])["zones"] if z["sourceRecordId"] == r["관리번호"]]
        assert len(zones) == 1
        zone = zones[0]
        assert zone["place"] == (r["배출장소"] or None)
        places = {x["wasteType"]: x["place"] for x in zone["rules"]}
        assert places["temporary_bulk"] == (r["일시적다량폐기물배출장소"] or None)
        assert all(places[t] == (r["배출장소"] or None) for t in ("general", "food", "recyclable"))
        single = repo.for_district(r["시군구명"], "temporary_bulk")["zones"]
        assert [x for z in single if z["sourceRecordId"] == r["관리번호"] for x in z["rules"]] == \
            [x for x in zone["rules"] if x["wasteType"] == "temporary_bulk"]
        differ += r["배출장소"] != r["일시적다량폐기물배출장소"]
        checked += 1
    assert (checked, differ) == (32, 30)
    dongbu = repo.for_district("기장군", area="동부리")
    assert [(z["managementArea"], z["placeType"], z["match"]) for z in dongbu["zones"]] == [("1구역", "문전수거", "applies")]
    assert [(z["managementArea"], z["placeType"]) for z in dongbu["excludedZones"]] == [("1구역", "기타")]
    assert "제외" in dongbu["excludedZones"][0]["targetArea"]  # 원천 제외 조건 보존


# ── 실제 파일 부분 손상(독립 재현과 같은 조작) ──────────────────────────────────────────────────

def _hash(conn, table):
    import hashlib

    rows = conn.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()  # noqa: S608
    return len(rows), hashlib.sha256(repr([{k: v for k, v in r.items() if k != "collected_at"} for r in rows]).encode()).hexdigest()


def test_real_partial_damage_keeps_existing_data(db_conn, real_station_files, real_waste_file):
    from app.collectors.public_files import decode_text

    stations.collect(db_conn, *real_station_files, now=NOW)
    waste.collect(db_conn, real_waste_file, now=NOW)
    st_before, ws_before = _hash(db_conn, "subway_stations"), _hash(db_conn, "waste_disposal_rules")
    src_before = snapshot(db_conn, "data_sources")
    assert (st_before[0], ws_before[0]) == (140, 128)

    btc_meta, btc = real_station_files[0]
    lines = decode_text(btc)[0].splitlines()
    lines[5] = lines[5].rsplit(",", 1)[0]
    damaged = "\r\n".join(lines).encode("cp949")
    with pytest.raises(CollectError) as caught:
        stations.collect(db_conn, (btc_meta, damaged), real_station_files[1], now=NOW)
    assert caught.value.code == "SOURCE_PARTIAL"

    table = list(csv.reader(io.StringIO(decode_text(real_waste_file[1])[0], newline="")))

    def encoded(rows):
        buf = io.StringIO(newline="")
        csv.writer(buf, lineterminator="\r\n").writerows(rows)
        return real_waste_file[0], buf.getvalue().encode("cp949")

    cut = [r[:] for r in table]
    cut[3] = cut[3][:-1]
    code_swap = [r[:] for r in table]
    code_swap[3][0] = "3380000"
    dup_id = [r[:] for r in table]
    dup_id[3][1] = dup_id[2][1]
    for rows, code in ((cut, "SOURCE_PARTIAL"), (code_swap, "REGION_CODE_MISMATCH"), (dup_id, "RECORD_ID_CONFLICT")):
        with pytest.raises(CollectError) as caught:
            waste.collect(db_conn, encoded(rows), now=NOW)
        assert caught.value.code == code
        job = last_job(db_conn, "waste")
        assert (job["status"], job["kept_existing_data"]) == ("failed", True)
    assert _hash(db_conn, "subway_stations") == st_before and _hash(db_conn, "waste_disposal_rules") == ws_before
    assert snapshot(db_conn, "data_sources") == src_before
    assert last_job(db_conn, "stations")["status"] == "failed"


# ── 실제 파일 행 누락(Codex 재검증 재현과 같은 조작) ─────────────────────────────────────────────

def _csv_bytes(rows):
    buf = io.StringIO(newline="")
    csv.writer(buf, lineterminator="\r\n").writerows(rows)
    return buf.getvalue().encode("cp949")


def test_real_missing_rows_are_rejected_and_hashes_kept(db_conn, real_station_files, real_waste_file):
    from app.collectors.public_files import decode_text
    from app.collectors.xlsx import read_first_sheet

    stations.collect(db_conn, *real_station_files, now=NOW)
    waste.collect(db_conn, real_waste_file, now=NOW)
    st, ws, src = _hash(db_conn, "subway_stations"), _hash(db_conn, "waste_disposal_rules"), snapshot(db_conn, "data_sources")
    assert (st[0], ws[0]) == (140, 128)
    (bm, bc), (sm, sc) = real_station_files
    btc_rows = list(csv.reader(io.StringIO(decode_text(bc)[0], newline="")))
    table = read_first_sheet(sc)
    cases = [
        ((bm, _csv_bytes([r for r in btc_rows if r[2] != "다대포해수욕장"])), (sm, sc)),
        ((bm, bc), (sm, make_xlsx([r for r in table if not (len(r) > 1 and r[1] == "부전역")]))),  # 동해선 역
        ((bm, bc), (sm, make_xlsx([r for r in table if not (len(r) > 1 and r[1] == "다대포해수욕장")]))),  # 좌표 후퇴
    ]
    for btc_src, std_src in cases:
        with pytest.raises(CollectError) as caught:
            stations.collect(db_conn, btc_src, std_src, now=NOW)
        assert caught.value.code == "SOURCE_MISSING_EXISTING"
    rows = list(csv.reader(io.StringIO(decode_text(real_waste_file[1])[0], newline="")))
    ix = {k: i for i, k in enumerate(rows[0])}
    for kept in ([r for r in rows if r[ix["시군구명"]] != "중구"],
                 [r for r in rows if not (r[ix["시군구명"]] == "사하구" and r[ix["관리구역명"]] == "3구역")]):
        with pytest.raises(CollectError) as caught:
            waste.collect(db_conn, (real_waste_file[0], _csv_bytes(kept)), now=NOW)
        assert caught.value.code == "SOURCE_MISSING_EXISTING"
    seogu = next(r for r in rows[1:] if r[ix["시군구명"]] == "서구")
    junggu = next(r for r in rows[1:] if r[ix["시군구명"]] == "중구")
    wrong_d = [*seogu]
    wrong_d[ix["관리번호"]], wrong_d[ix["데이터갱신구분"]] = junggu[ix["관리번호"]], "D"
    with pytest.raises(CollectError) as caught:
        waste.collect(db_conn, (real_waste_file[0], _csv_bytes([rows[0], wrong_d])), now=NOW, mode="incremental")
    assert caught.value.code == "DELETE_REGION_MISMATCH"
    assert _hash(db_conn, "subway_stations") == st and _hash(db_conn, "waste_disposal_rules") == ws
    assert snapshot(db_conn, "data_sources") == src
    yeongdo = WasteRuleRepository(db_conn).for_district("영도구", area="동삼1동")
    assert {z["match"] for z in yeongdo["zones"]} == {"uncertain"} and all("공동주택" in (z["targetArea"] or "") or z["matchReason"]
                                                                          for z in yeongdo["zones"])
    assert any("공동주택" in z["matchReason"] for z in yeongdo["zones"])  # 원천 적용 조건 안내


def test_real_area_judgement_is_never_overconfident(real_waste_file):
    """실제 32개 관리구역: applies는 대상지역 문구를 완전히 해석했고 질의가 그 목록의 독립 원소일 때만."""
    import re as _re

    from app.collectors.public_files import decode_text
    from app.waste_areas import _parse, _segments, classify

    rows = list(csv.DictReader(io.StringIO(decode_text(real_waste_file[1])[0], newline="")))
    counts: dict = {}
    for r in rows:
        included = _segments(r["관리구역대상지역명"])[0]
        elements = _parse(included) if included.strip() else []
        names = set(_re.findall(r"[가-힣]+\d*(?:동|리|읍|면|구|군)", r["관리구역대상지역명"].replace(" ", ""))) | {"초량동", "동삼1동", "기장읍"}
        for name in names:
            result = classify(name, r["관리구역명"], r["관리구역대상지역명"])[0]
            counts[result] = counts.get(result, 0) + 1
            if result == "applies":
                assert elements is not None, (r["관리번호"], name)  # 해석 못 한 문구에서 applies 금지
                assert any((n == name and not kids and not part) or (name in kids and not part) for n, kids, part in elements) or \
                    (not included.strip() and name == r["관리구역명"])
    assert counts.get("applies", 0) > 50 and counts.get("uncertain", 0) > 0 and counts.get("excluded", 0) > 0  # 일괄 uncertain 아님
    by = {(r["시군구명"], r["관리구역명"], r["배출장소유형"]): r for r in rows}
    target = lambda key: (by[key]["관리구역명"], by[key]["관리구역대상지역명"])  # noqa: E731
    assert classify("초량동", *target(("동구", "부산 동구", "문전수거")))[0] == "applies"
    assert classify("기장읍", *target(("기장군", "1구역", "문전수거")))[0] == "uncertain"
    assert classify("동부리", *target(("기장군", "1구역", "문전수거")))[0] == "applies"
    assert classify("동부리", *target(("기장군", "1구역", "기타")))[0] == "excluded"
    assert classify("동삼1동", *target(("영도구", "A구역", "거점수거")))[0] == "uncertain"


def test_cli_help_matches_deletion_policy(capsys):
    from app.cli import main

    with pytest.raises(SystemExit):
        main(["collect", "--help"])
    help_text = " ".join(capsys.readouterr().out.split())
    assert "없는 규칙 삭제" not in help_text and "전체 수집을 거부" in help_text and "누락만으로 삭제하지 않음" in help_text
    assert "D로 표시" in help_text and "운영 사용 차단" in help_text


@pytest.mark.parametrize("query, area, target, district, expected", [
    ("우동", "해운대구", "해운대구", "해운대구", "uncertain"),  # 구 전체 규칙: 동 소속은 확인 필요(누락하지 않음)
    ("해운대구", "해운대구", "해운대구", "해운대구", "applies"),
    ("부산광역시 해운대구", "해운대구", "해운대구", "해운대구", "applies"),
    ("연산동", "관내 2개구역", "연제구", "연제구", "uncertain"),
    ("학교", "해운대구", "해운대구", "해운대구", None),  # 지역명이 아닌 질의
    ("우동", "해운대구", "해운대구", None, None),  # 조회 구·군을 모르면 구 전체로 보지 않음
    ("우동", "1구역", "해운대구 일부", "해운대구", None),  # 구 전체가 명확하지 않음
    ("초량동", "부산 동구", "초량동, 수정동", "동구", "applies"),  # 동 목록 규칙은 기존대로
])
def test_whole_district_rules(query, area, target, district, expected):
    from app.waste_areas import classify

    assert classify(query, area, target, district)[0] == expected


@pytest.mark.parametrize("query, target, expected", [
    ("초량동", "초량동(일부, 수정동 제외", "uncertain"),  # 괄호 불일치 제외 문구: 앞부분 전체를 제외로 확정하지 않음
    ("수정동", "초량동(일부, 수정동 제외", "uncertain"),
    ("좌천동", "초량동(일부, 수정동 제외", None),  # 문구에 없는 지역
    ("부곡4동", "부곡1,4동(일부 제외", "uncertain"),  # 줄임 표기도 확인 필요
    ("동부리", "기장읍(동부리, 서부리) 제외 (타종수거)", "excluded"),  # 정상 제외 문구는 기존대로
    ("청학2동", "공동주택※ 제외 : 청학2동 공동주택", "uncertain"),
])
def test_unbalanced_exclusion_is_uncertain(query, target, expected):
    from app.waste_areas import classify

    assert classify(query, "1구역", target, "동구")[0] == expected


def test_real_whole_district_zones_are_returned_for_dong_queries(db_conn, real_waste_file):
    waste.collect(db_conn, real_waste_file, now=NOW)
    repo = WasteRuleRepository(db_conn)
    for district, dong in (("해운대구", "우동"), ("연제구", "연산동")):
        zones = repo.for_district(district, area=dong)["zones"]
        assert len(zones) == 1 and zones[0]["match"] == "uncertain" and zones[0]["targetArea"] == district  # 원문과 함께
        assert repo.for_district(district, area=district)["zones"][0]["match"] == "applies"
    assert [z["match"] for z in repo.for_district("기장군", area="동부리")["zones"]] == ["applies"]  # 기존 판정 유지
    assert repo.for_district("동구", area="초량동")["zones"][0]["match"] == "applies"
