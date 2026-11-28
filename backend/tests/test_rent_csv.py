"""DATA-02 대체 CSV 수집·행정동 연결·통계(collectors/rent_csv.py) 집중 테스트.

- 합성: 실거래가 CSV(CP949·안내문)·행정안전부 고정폭 코드·도로명주소 전체분(| 구분)을 바이트로 만든다. 금액·지번·동 이름은 가짜다.
- 실제: data/raw/rent·addresses와 school-map의 행정동 코드 파일이 있으면 불변식만 확인(개수는 원천에서 직접 셈), 없으면 건너뛴다.
"""
import csv
import io
import zipfile
from datetime import date, datetime, timezone
from pathlib import Path

import psycopg
import pytest

from app.collectors import CollectError
from app.collectors import rent_csv as rc

NOW = datetime(2026, 11, 28, 12, tzinfo=timezone.utc)
ROOT = Path(__file__).resolve().parents[2]
REAL_CSV = ROOT / "data/raw/rent/아파트(전월세)_실거래가_20261128191317.csv"
REAL_ADDR = ROOT / "data/raw/addresses/202610_도로명주소 한글_전체분.zip"
REAL_JS = ROOT.parent / "movehome-school-map/data/raw/admin_dongs/jscode20261111.zip"
DISTRICTS = {"중구": "26110", "해운대구": "26350"}

# 합성 행정구역: 중구 A동(법정동 가동 → 행정동 A제1동 하나), 해운대구 B동(법정동 나동 → 행정동 B제1동·B제2동 둘)
ADMIN = [("2611051000", "중구", "A제1동", "19950101"), ("2635051000", "해운대구", "B제1동", "19950101"),
         ("2635052000", "해운대구", "B제2동", "20260601")]  # B제2동은 2026-06-01 신설(분동)
LEGAL = [("2611010100", "중구", "가동", ""), ("2635010500", "해운대구", "나동", "")]
MIX = [("2611051000", "2611010100", "19950101"), ("2635051000", "2635010500", "19950101"), ("2635052000", "2635010500", "20260601")]


def fixed(header, rows) -> bytes:
    def line(values):
        return b"".join(v.encode("cp949").ljust(w + 1, b" ") for (_, w), v in zip(header, values))
    return b"\n".join([line([h for h, _ in header])] + [line(r) for r in rows]) + b"\n"


def jscode(tmp_path, admin=ADMIN, legal=LEGAL, mix=MIX) -> Path:
    h = [("행정동코드", 10), ("시도명", 32), ("시군구명", 30), ("읍면동명", 30), ("생성일자", 8), ("말소일자", 8)]
    b = [("법정동코드", 10), ("시도명", 32), ("시군구명", 30), ("읍면동명", 30), ("동리명", 30), ("생성일자", 8), ("말소일자", 8)]
    m = [("행정동코드", 10), ("시도명", 32), ("시군구명", 30), ("읍면동명", 30), ("법정동코드", 10), ("동리명", 30), ("생성일자", 8), ("말소일자", 8)]
    path = tmp_path / "jscode20261111.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("KIKcd_H.20261111", fixed(h, [[c, "부산광역시", gu, n, d, ""] for c, gu, n, d in admin]
                                             + [["2611099000", "부산광역시", "중구", "폐지동", "19950101", "20200101"]]))
        z.writestr("KIKcd_B.20261111", fixed(b, [[c, "부산광역시", gu, n, ri, "19950101", ""] for c, gu, n, ri in legal]))
        z.writestr("KIKmix.20261111", fixed(m, [[hc, "부산광역시", "", "", bc, "", d, ""] for hc, bc, d in mix]))
    return path


def address_zip(tmp_path, buildings, related=()) -> Path:
    """buildings: (관리번호, 법정동코드, 산, 본번, 부번, 행정동코드). related: (관리번호, 법정동코드, 산, 본번, 부번)."""
    main = "\r\n".join("|".join([mg, b, "부산광역시", "합성구", "합성동", "", m, str(n1), str(n2), "261103000000", "합성로", "0", "1", "0",
                                 adm, "합성동", "48000", "", "20200101", "1", "", "", "", ""]) for mg, b, m, n1, n2, adm in buildings)
    rel = "\r\n".join("|".join([mg, b, "부산광역시", "합성구", "합성동", "", m, str(n1), str(n2), "261103000000", "0", "1", "0", ""])
                      for mg, b, m, n1, n2 in related)
    path = tmp_path / "202610_도로명주소 한글_전체분.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("rnaddrkor_busan.txt", (main + "\r\n").encode("cp949"))
        z.writestr("jibun_rnaddrkor_busan.txt", ((rel + "\r\n") if rel else "").encode("cp949"))
    return path


def tx(no, place="부산광역시 중구 가동", jibun="10", kind="월세", deposit="1,000", rent="50", ym="202605", day="15", area="59.9", ctype="신규"):
    return [str(no), place, jibun, "0010", "0000", "합성아파트", kind, area, ym, day, deposit, rent, "5", "2010", "합성로 1",
            "202606~202806", ctype, "-", "", "", "아파트"]


PREAMBLE = ['□ 본 서비스에서 제공하는 정보는 법적인 효력이 없으므로 참고용으로만 활용하시기 바랍니다.', '', '□ 검색조건',
            '계약일자 : 2025-11-01 ~ 2026-10-31', '실거래구분 : 아파트(전월세)', '주소구분 : 지번주소', '시도 : 부산광역시']


def csv_file(tmp_path, rows, name="아파트(전월세)_실거래가_20261128191317.csv", preamble=PREAMBLE, header=rc.HEADER) -> Path:
    out = io.StringIO()
    writer = csv.writer(out, quoting=csv.QUOTE_ALL, lineterminator="\n")
    for line in preamble:
        writer.writerow([line])
    writer.writerow(header)
    writer.writerows(rows)
    path = tmp_path / name
    path.write_bytes(out.getvalue().encode("cp949"))
    return path


# ── CSV 파싱 ──
def test_parse_fields_types_and_identical_rows_kept(tmp_path):
    rows = [tx(1), tx(2), tx(3, kind="전세", deposit="25,000", rent="0"), tx(4, jibun="산12-3"), tx(5, jibun="BL-7"), tx(6, kind="월세", rent="0")]
    parsed = rc.parse_csv(csv_file(tmp_path, rows), DISTRICTS, rc.load_codes(jscode(tmp_path)))
    assert parsed.period == (date(2025, 11, 1), date(2026, 10, 31)) and parsed.encoding == "cp949"
    assert parsed.downloaded_at.isoformat() == "2026-11-28T19:13:17+09:00"
    first = parsed.rows[0]
    assert (first.district_code, first.legal_dong_code, first.deposit_manwon, first.monthly_rent_manwon, first.contract_date) == (
        "26110", "2611010100", 1000, 50, date(2026, 5, 15))
    assert parsed.identical_rows == 2 and len(parsed.rows) == 6  # 1·2번은 모든 열이 같아도 둘 다 보존
    assert (parsed.rows[3].mountain, parsed.rows[3].main_no, parsed.rows[3].sub_no) == (True, 12, 3)
    assert parsed.rows[4].main_no is None  # 블록 지번
    assert parsed.rows[5].type_conflict and parsed.stats["type_conflict"] == 1  # 월세로 표시됐는데 월세 0원


@pytest.mark.parametrize("make, code", [
    (lambda p: csv_file(p, [tx(1), tx(3)]), "SOURCE_PARTIAL"),  # 행 번호가 끊김(중간 누락)
    (lambda p: csv_file(p, [tx(1), tx(2)[:-1]]), "SOURCE_PARTIAL"),  # 열이 모자란 행(잘린 파일)
    (lambda p: csv_file(p, [tx(1, place="서울특별시 중구 가동")]), "SOURCE_BAD_RESPONSE"),
    (lambda p: csv_file(p, [tx(1, deposit="천만")]), "SOURCE_BAD_TYPE"),
    (lambda p: csv_file(p, [tx(1, ym="202611")]), "SOURCE_BAD_RESPONSE"),  # 검색 기간 밖 계약
    (lambda p: csv_file(p, [tx(1)], preamble=PREAMBLE[:3]), "SOURCE_FORMAT"),  # 검색조건 없음
    (lambda p: csv_file(p, [tx(1)], header=rc.HEADER[:-1] + ("유형",)), "SOURCE_FORMAT"),
    (lambda p: csv_file(p, []), "SOURCE_EMPTY"),
])
def test_parse_rejects_partial_or_bad_files(tmp_path, make, code):
    with pytest.raises(CollectError) as err:
        rc.parse_csv(make(tmp_path), DISTRICTS, rc.load_codes(jscode(tmp_path)))
    assert err.value.code == code


# ── 행정동 연결 ──
def linked(tmp_path, row, buildings=(), related=(), use_address=True):
    codes = rc.load_codes(jscode(tmp_path))
    parsed = rc.parse_csv(csv_file(tmp_path, [row]), DISTRICTS, codes)
    addresses = rc.load_addresses(address_zip(tmp_path, buildings, related), codes) if use_address else None
    return rc.link(parsed.rows[0], codes, addresses)


B_PLACE = "부산광역시 해운대구 나동"


@pytest.mark.parametrize("row, buildings, related, expected", [
    (tx(1), (), (), ("2611051000", "relation_unique", None)),  # 법정동이 행정동 하나에만 속함
    (tx(1), [("M1", "2611010100", "0", 10, 0, "2611051000")], (), ("2611051000", "relation_unique", None)),  # 주소 DB도 같음
    (tx(1), [("M1", "2611010100", "0", 10, 0, "2635051000")], (), (None, None, "relation_address_conflict")),
    (tx(1, place=B_PLACE), [("M1", "2635010500", "0", 10, 0, "2635051000")], (), ("2635051000", "address_db", None)),
    (tx(1, place=B_PLACE), [("M1", "2635010500", "0", 99, 0, "2635051000")], [("M1", "2635010500", "0", 10, 0)],
     ("2635051000", "address_db", None)),  # 관련지번으로 찾음
    (tx(1, place=B_PLACE), [("M1", "2635010500", "0", 10, 0, "2635051000"), ("M2", "2635010500", "0", 10, 0, "2635052000")], (),
     (None, None, "multi_admin_parcel_ambiguous")),  # 같은 지번이 두 행정동을 가리킴
    (tx(1, place=B_PLACE), [("M1", "2635010500", "0", 77, 0, "2635051000")], (), (None, None, "multi_admin_parcel_not_found")),
    (tx(1, place=B_PLACE), [("M1", "2635010500", "0", 10, 0, "2611051000")], (), (None, None, "address_admin_outside_relation")),
    (tx(1, place=B_PLACE, jibun="BL-3"), (), (), (None, None, "multi_admin_non_numeric_jibun")),
    (tx(1, place=B_PLACE, ym="202605"), [("M1", "2635010500", "0", 10, 0, "2635052000")], (),
     (None, None, "admin_changed_after_contract")),  # 계약(2026-05) 뒤에 생긴 행정동(2026-06 분동)
    (tx(1, place=B_PLACE, ym="202607"), [("M1", "2635010500", "0", 10, 0, "2635052000")], (), ("2635052000", "address_db", None)),
    (tx(1, place="부산광역시 중구 없는동"), (), (), (None, None, "legal_dong_unmatched")),
])
def test_link_rules(tmp_path, row, buildings, related, expected):
    assert linked(tmp_path, row, buildings, related) == expected


def test_shared_legal_dong_without_address_db_stays_unresolved(tmp_path):
    assert linked(tmp_path, tx(1, place=B_PLACE), use_address=False) == (None, None, "multi_admin_no_address_db")
    assert linked(tmp_path, tx(1), use_address=False) == ("2611051000", "relation_unique", None)


# ── 적재·통계(테스트 DB 임시 스키마) ──
def sample_rows(n_a=6, n_b=3, n_unresolved=2):
    rows = [tx(i + 1, deposit=f"{1000 + 100 * i:,}", rent=str(40 + i)) for i in range(n_a)]
    rows += [tx(len(rows) + i + 1, place=B_PLACE, jibun="10", kind="전세", deposit="20,000", rent="0", ym="202607") for i in range(n_b)]
    rows += [tx(len(rows) + i + 1, place=B_PLACE, jibun="77", kind="전세", deposit="30,000", rent="0", ym="202607") for i in range(n_unresolved)]
    rows.append(tx(len(rows) + 1, kind="월세", rent="0"))  # 구분 충돌
    rows.append(tx(len(rows) + 1))  # 첫 행과 모든 열이 같음
    rows[-1] = tx(len(rows), deposit="1,000", rent="40")
    return rows


def run(db_conn, tmp_path, rows, name="아파트(전월세)_실거래가_20261128191317.csv"):
    codes_zip = jscode(tmp_path)
    addr = address_zip(tmp_path, [("M1", "2635010500", "0", 10, 0, "2635052000")])
    return rc.collect(db_conn, csv_file(tmp_path, rows, name), codes_zip, addr, now=NOW)


def state(conn):
    return (conn.execute("SELECT id, status, sha256 FROM apt_rent_csv_files ORDER BY id").fetchall(),
            conn.execute("SELECT count(*) AS n FROM apt_rent_csv_transactions").fetchone()["n"],
            conn.execute("SELECT * FROM apt_rent_csv_stats ORDER BY 1, 2, 3, 4, 5, 6, 7").fetchall())


def test_collect_links_counts_and_is_idempotent(db_conn, tmp_path):
    rows = sample_rows()
    result = run(db_conn, tmp_path, rows)
    assert result.stats["inserted_rows"] == len(rows) and result.stats["linked"] == len(rows) - 2
    assert result.stats["unresolved_multi_admin_parcel_not_found"] == 2
    tx_rows = db_conn.execute("SELECT * FROM apt_rent_csv_transactions ORDER BY row_no").fetchall()
    assert all((r["admin_dong_code"] is None) == (r["unresolved_reason"] is not None) for r in tx_rows)
    assert db_conn.execute("SELECT count(*) AS n FROM apt_rent_csv_transactions WHERE deposit_manwon = 1000 AND monthly_rent_manwon = 40").fetchone()["n"] == 2
    before = state(db_conn)
    again = run(db_conn, tmp_path, rows)  # 같은 파일 재수집: 중복 적재 없음
    assert again.stats["unchanged_file"] == 1 and again.stats["inserted_rows"] == 0 and state(db_conn) == before
    assert db_conn.execute("SELECT count(*) AS n FROM apt_rent_transactions").fetchone()["n"] == 0  # API 표는 건드리지 않는다


def test_no_double_counting_and_min_sample(db_conn, tmp_path):
    rows = sample_rows()
    run(db_conn, tmp_path, rows)
    stats = {(r["scope"], r["area_key"], r["housing_type"]): r for r in db_conn.execute(
        "SELECT * FROM apt_rent_csv_stats WHERE contract_scope = 'all' AND area_band = 'all'").fetchall()}
    a_monthly = stats[("admin_dong", "2611051000", "monthly")]
    assert a_monthly["sample_count"] == 7 and a_monthly["sample_level"] == "low" and a_monthly["deposit_avg"] is not None
    assert a_monthly["possible_unlinked"] == 0  # 구분 충돌 1건은 통계에서 빠진다
    b2 = stats[("admin_dong", "2635052000", "jeonse")]
    assert b2["sample_count"] == 3 and b2["sample_level"] == "insufficient" and b2["deposit_avg"] is None  # 5건 미만이면 값 숨김
    assert b2["possible_unlinked"] == 2  # 미확정 2건은 B제1동·B제2동 어느 쪽 통계에도 넣지 않고 '가능성'으로만 센다
    # 거래 하나는 많아야 한 행정동: 행정동 통계 합 + 미확정 = 구분 충돌 아닌 전체
    linked = sum(r["sample_count"] for k, r in stats.items() if k[0] == "admin_dong")
    unresolved = db_conn.execute("SELECT count(*) AS n FROM apt_rent_csv_transactions WHERE admin_dong_code IS NULL AND NOT type_conflict").fetchone()["n"]
    total = db_conn.execute("SELECT count(*) AS n FROM apt_rent_csv_transactions WHERE NOT type_conflict").fetchone()["n"]
    assert linked + unresolved == total
    info = rc.admin_stats(db_conn, "2635052000", "jeonse")
    assert info["complete"] is False and info["possible_unlinked"] == 2 and info["avg_deposit"] is None and info["min_samples"] == 5
    assert rc.admin_stats(db_conn, "2611051000", "monthly")["complete"] is True


def test_new_file_supersedes_without_deleting_and_old_cannot_reload(db_conn, tmp_path):
    run(db_conn, tmp_path, sample_rows())
    newer = run(db_conn, tmp_path, sample_rows(n_a=8), "아파트(전월세)_실거래가_20261201090000.csv")
    files = db_conn.execute("SELECT id, status FROM apt_rent_csv_files ORDER BY id").fetchall()
    assert [f["status"] for f in files] == ["superseded", "active"]
    counts = db_conn.execute("SELECT file_id, count(*) AS n FROM apt_rent_csv_transactions GROUP BY 1 ORDER BY 1").fetchall()
    assert [c["n"] for c in counts] == [13, 15]  # 이전 스냅숏 행도 보존
    assert {r["file_id"] for r in db_conn.execute("SELECT DISTINCT file_id FROM apt_rent_csv_stats").fetchall()} >= {newer.stats["file_id"]}
    assert rc.admin_stats(db_conn, "2611051000", "monthly")["samples"] == 9  # 활성 스냅숏만(합산 없음)
    with pytest.raises(CollectError) as err:
        run(db_conn, tmp_path, sample_rows())  # 이전(대체된) 파일 다시 넣기
    assert err.value.code == "SNAPSHOT_SUPERSEDED"


def test_bad_file_or_db_error_keeps_previous_snapshot(db_conn, tmp_path, monkeypatch):
    run(db_conn, tmp_path, sample_rows())
    before = state(db_conn)
    with pytest.raises(CollectError):
        run(db_conn, tmp_path, [tx(1), tx(3)], "아파트(전월세)_실거래가_20261201090000.csv")  # 부분 파일
    assert state(db_conn) == before
    original = rc.compute_stats

    def boom(*args, **kwargs):
        raise psycopg.errors.CheckViolation("synthetic")

    monkeypatch.setattr(rc, "compute_stats", boom)
    with pytest.raises(CollectError) as err:
        run(db_conn, tmp_path, sample_rows(n_a=8), "아파트(전월세)_실거래가_20261202090000.csv")
    assert err.value.code == "DB_ERROR" and state(db_conn) == before  # 새 스냅숏·비활성화 모두 롤백
    monkeypatch.setattr(rc, "compute_stats", original)
    job = db_conn.execute("SELECT failure_code, kept_existing_data FROM collection_jobs WHERE dataset = 'rent_csv' ORDER BY created_at DESC LIMIT 1").fetchone()
    assert job == {"failure_code": "DB_ERROR", "kept_existing_data": True}


# ── 실제 원천(있을 때만) ──
real = pytest.mark.skipif(not (REAL_CSV.exists() and REAL_ADDR.exists() and REAL_JS.exists()), reason="실제 원천 파일 없음")
BUSAN = {"중구": "26110", "서구": "26140", "동구": "26170", "영도구": "26200", "부산진구": "26230", "동래구": "26260", "남구": "26290",
         "북구": "26320", "해운대구": "26350", "사하구": "26380", "금정구": "26410", "강서구": "26440", "연제구": "26470",
         "수영구": "26500", "사상구": "26530", "기장군": "26710"}


@real
def test_real_files_invariants():
    codes = rc.load_codes(REAL_JS)
    columns = rc.check_address_columns(REAL_ADDR, codes)
    assert columns["admin_code_active"] == columns["legal_code_active"] == columns["rows"] > 0  # 주소 DB 열 의미 확인
    parsed = rc.parse_csv(REAL_CSV, BUSAN, codes)
    raw_rows = sum(1 for line in REAL_CSV.read_bytes().decode("cp949").splitlines() if line.startswith('"') and line[1:2].isdigit())
    assert len(parsed.rows) == raw_rows and parsed.stats["jeonse"] + parsed.stats["monthly"] == len(parsed.rows)
    assert {r.district_code for r in parsed.rows} == set(BUSAN.values()) and all(r.legal_dong_code for r in parsed.rows)
    addresses = rc.load_addresses(REAL_ADDR, codes)
    results = [rc.link(r, codes, addresses) for r in parsed.rows]
    assert all((a is None) == (reason is not None) for a, _, reason in results)
    assert all(a in codes.relations[r.legal_dong_code] for r, (a, _, _) in zip(parsed.rows, results) if a)  # 공식 관할 관계 안에서만 연결
