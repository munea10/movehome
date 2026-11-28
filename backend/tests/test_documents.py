"""정착 안내 문서 수집·정제·분할·색인(DATA-07, COMP-09·11·14). 합성 페이지와 가짜 전송 계층을 쓰며 외부로 나가지 않는다."""
import hashlib
import math
from datetime import date, datetime

import httpx
import pytest

from tests.conftest import release_chroma

from app import rag_index
from app.chunking import HARD_LIMIT, TARGET_TOKENS, split_document
from app.collectors import CollectError, documents
from app.collectors.benefits import KST
from app.collectors.documents import DATA07_PAGES, SUPPLEMENT_PAGES, Fetcher, Page, Rejected, collect, fetch_page, kogl_types, parse_district_page, parse_law_page
from app.collectors.html_text import extract_lines, find, parse
from app.config import Settings
from app.embeddings import DIMENSION, FILES, MAX_TOKENS, MODEL_ID, REVISION, E5Embedder, EmbeddingUnavailable, TextTooLong, _sha256, model_dir
from app.repositories import DocumentRepository, VectorIndexRepository
from app.vector_store import NATIONWIDE, RAGRetriever, VectorStore, connect_chroma

TODAY = date(2026, 11, 26)
NOW = datetime(2026, 11, 26, 10, tzinfo=KST)
MARK = "<a href='https://www.kogl.or.kr/info/licenseType{n}.do'><img alt='공공누리 제{n}유형' src='x.png'></a>"
BODY = "<h3>합성 안내</h3><p>합성 본문은 저녁 7시부터 밤 10시까지 배출한다는 안내입니다.</p>" + "".join(f"<p>추가 안내 문장 {i}번은 충분히 긴 합성 문장입니다.</p>" for i in range(30))


def gu_html(body=BODY, mark=MARK.format(n=1), extra="최종수정일 2026-10-01", footer="", box="<div class='open_box'>{mark}</div>"):
    """동래구 사이트 구조: 본문(#contents)과 이용허락 표시 블록(.open_box)이 #container 안에 있고, 공통 푸터는 밖에 있다."""
    return (f"<html><body><nav>메뉴</nav><div id='container'><main><article id='contents'>{body}</article></main>{box.format(mark=mark)}"
            f"<div>담당부서 {extra}</div></div><footer>{footer}</footer></body></html>")


PAGE = Page("d07-dongnae-x", "합성 문서", "동래구", "waste", "https://gu.test/index?menuCd=X")


# ── HTML 정제 ─────────────────────────────────────────────

def lines(html):
    return [("# " if line.heading else "") + line.text for line in extract_lines(parse(html))]


def test_removes_menus_scripts_comments_and_hidden_text():
    html = "<nav>메뉴</nav><script>alert(1)</script><style>a{}</style><!-- 주석 --><p>본문&nbsp; 첫 줄<br>둘째 줄</p><button>버튼</button><p style='display: none'>숨김</p><span class='blind'>숨김2</span><h2>제목</h2>"
    assert lines(html) == ["본문 첫 줄", "둘째 줄", "# 제목"]


def test_tables_keep_header_value_pairs():
    html = """<table><caption>가격표를 나타낸 표입니다</caption><thead><tr><th>규격</th><th>가격</th></tr></thead>
      <tbody><tr><td rowspan="2">일반</td><td>850원</td></tr><tr><td>1,280원</td></tr></tbody></table>"""
    assert lines(html) == ["규격: 일반 | 가격: 850원", "규격: 일반 | 가격: 1,280원"]
    two = "<table><tr><th colspan='2'>일반용</th><th>마대</th></tr><tr><th>10ℓ</th><th>20ℓ</th><th>50ℓ</th></tr><tr><td>430</td><td>850</td><td>4,490</td></tr></table>"
    assert lines(two) == ["일반용 10ℓ: 430 | 일반용 20ℓ: 850 | 마대 50ℓ: 4,490"]


def test_unclosed_and_broken_html_keeps_text():
    assert lines("<ul><li>하나<li>둘<ul><li>셋</ul></ul><p>넷<p>다섯") == ["하나", "둘", "셋", "넷", "다섯"]


def test_find_innermost_class():
    root = parse("<div class='c'>바깥<div class='c'>안</div></div>")
    assert find(root, ".c").text() == "안" and find(root, "#none") is None


# ── 이용 조건·날짜 ───────────────────────────────────────────

@pytest.mark.parametrize(
    ("mark", "ok"),
    [(MARK.format(n=1), "제1유형"), (MARK.format(n=2), "제2유형"), (MARK.format(n=3), None), (MARK.format(n=4), None), ("", None),
     (f"<!-- {MARK.format(n=1)} -->", None), (MARK.format(n=1) + MARK.format(n=4), None), ("<p>공공누리 안내</p>", None)],
)
def test_only_pages_with_usable_license_are_accepted(mark, ok):
    if ok:
        assert ok in parse_district_page(PAGE, gu_html(mark=mark), TODAY).license
    else:
        with pytest.raises(Rejected):
            parse_district_page(PAGE, gu_html(mark=mark), TODAY)


@pytest.mark.parametrize(
    "html",
    [
        gu_html(mark="", footer=MARK.format(n=1)),  # Codex 재현: 사이트 공통 푸터의 공공누리 링크만 있음
        gu_html(box="<div class='open_box' style='display:none'>{mark}</div>"),  # 숨긴 표시 블록
        gu_html(box="<div style='display: none'><div class='open_box'>{mark}</div></div>"),  # 숨긴 영역 안의 블록
        gu_html(box="<div class='open_box blind'>{mark}</div>"),
        gu_html(box="<template><div class='open_box'>{mark}</div></template>"),
        gu_html(box="<div class='open_box'>{mark}</div><div class='open_box'>{mark}</div>"),  # 블록이 둘
        gu_html(box="<div>{mark}</div>"),  # 표시 블록이 아닌 곳의 마크
    ],
)
def test_license_must_be_visible_page_block_not_footer(html):
    with pytest.raises(Rejected):
        parse_district_page(PAGE, html, TODAY)


def test_page_license_follows_each_site_block():
    seo = Page("d07-seo-x", "합성", "서구", "waste", "https://gu.test/index?menuCd=X")
    html = f"<html><body><div id='contents-wrap'><div class='content-inner'>{BODY}<div class='open-guide'>{MARK.format(n=2)}</div></div></div><footer>{MARK.format(n=1)}</footer></body></html>"
    assert "제2유형" in parse_district_page(seo, html, TODAY).license
    jung = Page("d07-jung-x", "합성", "중구", "waste", "https://gu.test/index?menuCd=X")
    html = f"<html><body><div id='content'>{BODY}<div class='nuri_wrap'>{MARK.format(n=1)}</div></div></body></html>"
    assert "제1유형" in parse_district_page(jung, html, TODAY).license
    with pytest.raises(Rejected):
        parse_district_page(jung, html.replace("nuri_wrap", "x"), TODAY)


def test_dates_are_not_invented():
    assert parse_district_page(PAGE, gu_html(), TODAY).base_date == date(2026, 10, 1)
    for extra in ("", "최종수정일 2027-01-01", "최종수정일 2026-13-40", "수정일 없음"):
        assert parse_district_page(PAGE, gu_html(extra=extra), TODAY).base_date is None


def test_body_stops_before_license_footer_and_short_pages_fail():
    body = BODY + "<p>본 저작물은 공공누리 조건</p><p>담당부서 : 합성과</p>"
    assert "저작물" not in parse_district_page(PAGE, gu_html(body=body), TODAY).body
    with pytest.raises(CollectError):
        parse_district_page(PAGE, gu_html(body="<p>짧음</p>"), TODAY)
    with pytest.raises(CollectError):
        parse_district_page(PAGE, f"<div id='container'><div>{BODY}</div><div class='open_box'>{MARK.format(n=1)}</div></div>", TODAY)


LAW = Page("s01-x", "합성 절차", NATIONWIDE, "move-in", "https://law.test/detail?seq=1")
OUTER = "<iframe class='law_static_content_frame' src='/CSA/template/hwp/csm/1/parsed/content.view.html?v=1'></iframe><p>이 정보는 2026-10-15 기준으로 작성된 것입니다.</p><p>영리 목적의 이용을 포함하여 자유로운 활용이 보장됩니다.</p>"
INNER = "<html><body><p><b>□ 합성 절차</b></p>" + "<p>- 이사한 날부터 14일 이내에 신고합니다(<a>규제</a><a>「합성법」 제1조</a>). 합성 설명이 이어집니다.</p>" * 1 + BODY + "</body></html>"


def test_law_page_requires_open_terms_and_keeps_original_values():
    found = parse_law_page(LAW, OUTER, INNER, TODAY)
    assert found.body.startswith("## 합성 절차\n- 이사한 날부터 14일 이내에 신고합니다(「합성법」 제1조).")
    assert found.base_date == date(2026, 10, 15) and found.source_id == "SUPP-01" and "법제처" in found.provider
    with pytest.raises(Rejected):
        parse_law_page(LAW, OUTER.replace("자유로운 활용이 보장됩니다", ""), INNER, TODAY)


# ── 가져오기 ───────────────────────────────────────────────

class Web:
    def __init__(self, robots="User-agent: *\nAllow: /", **pages):
        self.pages = pages
        self.robots = robots
        self.log = []

    def __call__(self, request):
        self.log.append(str(request.url))
        if request.url.path == "/robots.txt":
            value = self.robots
        else:
            value = self.pages.get(request.url.path, httpx.Response(404))
        if isinstance(value, list):
            value = value.pop(0) if len(value) > 1 else value[0]
        if isinstance(value, Exception):
            raise value
        return value if isinstance(value, httpx.Response) else httpx.Response(200, text=value)

    def fetcher(self):
        return Fetcher(httpx.Client(transport=httpx.MockTransport(self)), sleep=lambda s: None)


def test_robots_rules_are_respected():
    for robots in ("User-agent: *\nDisallow: /", httpx.Response(403), "<html>보안 장비 차단 안내</html>", httpx.Response(500)):
        web = Web(robots=robots, index=gu_html())
        with pytest.raises(Rejected):
            fetch_page(web.fetcher(), PAGE, TODAY)
        assert web.log == ["https://gu.test/robots.txt"]
    web = Web(robots=httpx.Response(404))
    web.pages["/index"] = gu_html()
    assert fetch_page(web.fetcher(), PAGE, TODAY).body


def test_blocked_page_is_rejected_and_other_host_redirect_fails():
    web = Web()
    web.pages["/index"] = httpx.Response(403)
    with pytest.raises(Rejected):
        fetch_page(web.fetcher(), PAGE, TODAY)
    web.pages["/index"] = httpx.Response(302, headers={"location": "https://other.test/"})
    with pytest.raises(CollectError):
        fetch_page(web.fetcher(), PAGE, TODAY)
    assert not any("other.test" in u for u in web.log)


def test_redirect_target_is_checked_against_robots_before_request():
    """Codex 재현: 허용된 주소가 robots.txt로 금지된 경로로 리다이렉트되면 그 경로도 요청했다."""
    web = Web(robots="User-agent: *\nDisallow: /private")
    web.pages["/index"] = httpx.Response(302, headers={"location": "/private/page"})
    web.pages["/private/page"] = gu_html()
    with pytest.raises(Rejected) as caught:
        fetch_page(web.fetcher(), PAGE, TODAY)
    assert str(caught.value) == "robots" and not any("/private" in u for u in web.log)


def test_robots_group_of_actual_user_agent_is_used():
    web = Web(robots="User-agent: MoveHomeBot\nDisallow: /\n\nUser-agent: *\nAllow: /", index=gu_html())
    fetcher = Fetcher(httpx.Client(transport=httpx.MockTransport(web), headers={"user-agent": "MoveHomeBot/1.0"}), sleep=lambda s: None)
    with pytest.raises(Rejected):
        fetch_page(fetcher, PAGE, TODAY)
    assert web.log == ["https://gu.test/robots.txt"]


def test_redirects_are_limited_and_https_only():
    web = Web()
    web.pages |= {f"/r{i}": httpx.Response(302, headers={"location": f"/r{i + 1}"}) for i in range(10)}
    web.pages["/index"] = httpx.Response(302, headers={"location": "/r0"})
    with pytest.raises(CollectError):
        fetch_page(web.fetcher(), PAGE, TODAY)
    assert len([u for u in web.log if "robots" not in u]) == Fetcher.MAX_REDIRECTS + 1
    web = Web()
    web.pages["/index"] = httpx.Response(302, headers={"location": "http://gu.test/plain"})
    with pytest.raises(CollectError):
        fetch_page(web.fetcher(), PAGE, TODAY)
    assert not any(u.startswith("http://") for u in web.log)


def test_transient_error_is_retried_once():
    web = Web()
    web.pages["/index"] = [httpx.Response(500), gu_html()]
    assert fetch_page(web.fetcher(), PAGE, TODAY).body
    web.pages["/index"] = [httpx.ReadTimeout("x"), httpx.ReadTimeout("x"), gu_html()]
    with pytest.raises(CollectError) as caught:
        fetch_page(web.fetcher(), PAGE, TODAY)
    assert caught.value.code == "SOURCE_TIMEOUT"


@pytest.mark.parametrize("src", ["https://evil.test/CSA/template/x.html", "/CSP/other.html", "/CSA/template/../../x.html?u=http://e", ""])
def test_law_frame_must_be_expected_path(src):
    web = Web()
    web.pages["/detail"] = OUTER.replace("/CSA/template/hwp/csm/1/parsed/content.view.html?v=1", src)
    with pytest.raises(CollectError):
        fetch_page(web.fetcher(), LAW, TODAY)


def test_manifest_is_consistent():
    pages = DATA07_PAGES + SUPPLEMENT_PAGES
    assert len({p.id for p in pages}) == len({p.url for p in pages}) == len(pages) and len(DATA07_PAGES) == 30
    assert {p.region for p in DATA07_PAGES} == {"중구", "서구", "동래구"} and {p.region for p in SUPPLEMENT_PAGES} == {NATIONWIDE} == {documents.NATIONWIDE}
    assert all(p.url.startswith(("https://www.bsjunggu.go.kr/", "https://www.bsseogu.go.kr/", "https://www.dongnae.go.kr/", "https://www.easylaw.go.kr/")) for p in pages)


# ── 적재 ───────────────────────────────────────────────────

@pytest.fixture
def web():
    site = Web()
    site.pages |= {"/index": gu_html(), "/detail": OUTER, "/CSA/template/hwp/csm/1/parsed/content.view.html": INNER}
    return site


PAGES = (PAGE, LAW)


def table(conn):
    return {r["id"]: r for r in conn.execute("SELECT * FROM documents ORDER BY id").fetchall()}


def run(conn, web, pages=PAGES):
    return collect(conn, web.fetcher(), pages=pages, now=NOW)


def test_collect_stores_and_is_idempotent(db_conn, web):
    first = run(db_conn, web)
    assert first.stats == {"inserted": 2, "updated": 0, "unchanged": 0, "fetched": 2, "rejected": 0, "withdrawn": 0, "pages": 2}
    rows = table(db_conn)
    gu = rows["d07-dongnae-x"]
    assert gu["district_code"] == "26260" and gu["license"] == "공공누리 제1유형(출처표시)" and gu["content_sha256"] == hashlib.sha256(gu["body"].encode()).hexdigest()
    assert rows["s01-x"]["district_code"] is None and rows["s01-x"]["source_id"] == "SUPP-01"
    sources = {r["id"]: r["base_date"] for r in db_conn.execute("SELECT id, base_date FROM data_sources").fetchall()}
    assert sources["DATA-07"] == sources["SUPP-01"] == TODAY and sources["DATA-01"] is None
    assert run(db_conn, web).stats["unchanged"] == 2
    web.pages["/index"] = gu_html(body=BODY.replace("7시", "8시"))
    assert run(db_conn, web).stats["updated"] == 1 and "8시" in table(db_conn)["d07-dongnae-x"]["body"]


def test_failure_keeps_existing_documents(db_conn, web):
    run(db_conn, web)
    before = table(db_conn)
    for path, value, code in (("/detail", httpx.Response(500), "SOURCE_UNAVAILABLE"), ("/index", "<div id='container'><div class='open_box'>" + MARK.format(n=1) + "</div></div>", "SOURCE_BAD_RESPONSE"), ("/index", gu_html(body="<p>" + "줄어든 본문 " * 25 + "</p>"), "CONTENT_SHRUNK")):
        saved = web.pages[path]
        web.pages[path] = value
        with pytest.raises(CollectError) as caught:
            run(db_conn, web)
        assert caught.value.code == code and table(db_conn) == before
        job = db_conn.execute("SELECT * FROM collection_jobs ORDER BY created_at DESC LIMIT 1").fetchone()
        assert (job["dataset"], job["status"], job["failure_code"], job["kept_existing_data"]) == ("documents", "failed", code, True)
        web.pages[path] = saved


def test_document_losing_permission_is_withdrawn_not_deleted(db_conn, web):
    run(db_conn, web)
    web.pages["/index"] = gu_html(mark=MARK.format(n=4))
    result = run(db_conn, web)
    assert result.rejected == {"d07-dongnae-x": "license"} and result.stats["withdrawn"] == 1
    row = table(db_conn)["d07-dongnae-x"]
    assert row["withdrawn_at"] is not None and row["body"]


# ── 분할 ───────────────────────────────────────────────────

def count(text):
    return len(text) // 2 + 4


def squeeze(text):
    return "".join(text.split())


def test_chunks_keep_every_word_and_stay_within_limit():
    body = "## 첫 제목\n" + "\n".join(f"{i}번째 문단은 기한 {i}일과 금액 {i},000원을 담은 합성 문장입니다." for i in range(60)) + "\n## 둘째 제목\n" + " | ".join(f"품목{i}: {i}천원" for i in range(200)) + "\n## 끝 안내"
    pieces = split_document("동래구 합성", body, count)
    joined = squeeze("\n".join(p.text for p in pieces))
    for line in body.replace("## ", "").split("\n"):
        assert all(squeeze(word) in joined for word in line.split(" ")), line[:30]
    assert max(p.tokens for p in pieces) <= TARGET_TOKENS + 5 < HARD_LIMIT < MAX_TOKENS
    assert all(p.text.startswith("[동래구 합성]") and p.tokens == count(p.text) for p in pieces)
    assert split_document("동래구 합성", body, count) == pieces  # 같은 입력이면 같은 결과


def test_chunks_repeat_heading_unit_and_overlap():
    body = "## 수수료\n(단위:천원)\n" + "\n".join(f"품목{i} 규격 설명이 조금 긴 합성 줄: {i}" for i in range(80))
    pieces = split_document("중구 수수료", body, count)
    assert len(pieces) > 2
    for p in pieces:
        assert "수수료" in p.text.split("\n")[1] and "(단위:천원)" in p.text
    last_line = pieces[0].text.split("\n")[-1]
    assert last_line in pieces[1].text  # 중첩


def test_very_long_unbroken_text_is_split_not_dropped():
    text = "가" * 3000
    pieces = split_document("x", text, count)
    assert sum(p.text.count("가") for p in pieces) >= 3000 and max(p.tokens for p in pieces) <= HARD_LIMIT


# ── 색인(가짜 임베딩, 실제 PostgreSQL·내장 ChromaDB) ─────────────────

class FakeTokenizer:
    def count(self, text, kind="passage"):
        return count(text)


class FakeEmbedder:
    tokenizer = FakeTokenizer()
    fail_after = None

    def embed_passages(self, texts):
        if self.fail_after is not None:
            self.fail_after -= 1
            if self.fail_after < 0:
                raise EmbeddingUnavailable("합성 실패")
        return [self.vector(t) for t in texts]

    def vector(self, text):
        out = [0.0] * DIMENSION
        for word in text.split():
            out[int(hashlib.sha256(word.encode()).hexdigest(), 16) % DIMENSION] += 1.0
        norm = math.sqrt(sum(v * v for v in out))
        return [v / norm for v in out]

    def embed(self, texts):
        return [self.vector(t) for t in texts]


@pytest.fixture
def chroma(tmp_path):
    yield connect_chroma(host=None, port=0, persist_dir=str(tmp_path / "chroma"))
    release_chroma()


def build(conn, chroma, embedder=None, minute=0, **options):
    return rag_index.build_index(conn, chroma, embedder or FakeEmbedder(), now=NOW.replace(minute=minute), prefix="test_settlement", **options)


def test_index_is_built_verified_and_activated(db_conn, web, chroma):
    run(db_conn, web)
    result = build(db_conn, chroma)
    active = VectorIndexRepository(db_conn).active()
    assert active["collection"] == result.collection and (active["document_count"], active["chunk_count"], active["dimension"]) == (2, result.chunks, 384)
    assert active["embedding_model"] == MODEL_ID and active["settings"]["target_tokens"] == TARGET_TOKENS
    assert sum(r["chunk_count"] for r in table(db_conn).values()) == result.chunks
    store = VectorStore(chroma, result.collection, embedding_model=MODEL_ID, create=False)
    hit = store.search(FakeEmbedder().vector("합성 본문은 저녁 7시부터 밤 10시까지"), top_k=1, regions=["동래구"])[0]
    assert hit.document_id == "d07-dongnae-x" and hit.source_url == PAGE.url and hit.region == "동래구" and hit.provider.endswith("공공누리 제1유형(출처표시)") and hit.base_date == "2026-10-01"
    regions = {h.region for h in RAGRetriever(store, FakeEmbedder(), min_score=0.0).retrieve("신고", districts=["서구"]).hits}
    assert regions == {NATIONWIDE}


def test_unchanged_documents_are_not_reindexed(db_conn, web, chroma):
    run(db_conn, web)
    first = build(db_conn, chroma)
    again = build(db_conn, chroma, minute=1)
    assert again.reused and again.collection == first.collection and len(chroma.list_collections()) == 1
    web.pages["/index"] = gu_html(body=BODY.replace("7시", "8시"))
    run(db_conn, web)
    changed = build(db_conn, chroma, minute=2)
    assert not changed.reused and changed.collection != first.collection
    assert {c.name for c in chroma.list_collections()} == {first.collection, changed.collection}  # 이전 컬렉션은 지우지 않는다.
    statuses = [r["status"] for r in db_conn.execute("SELECT status FROM vector_indexes ORDER BY id").fetchall()]
    assert statuses == ["retired", "active"]


@pytest.mark.parametrize("stage", ["embed", "verify", "activate"])
def test_failed_index_is_never_activated(db_conn, web, chroma, monkeypatch, stage):
    run(db_conn, web)
    first = build(db_conn, chroma)
    embedder = FakeEmbedder()
    if stage == "embed":
        embedder.fail_after = 1
    elif stage == "verify":
        monkeypatch.setattr(rag_index, "_verify", lambda *a: (_ for _ in ()).throw(rag_index.IndexBuildError("합성")))
    else:
        monkeypatch.setattr(VectorIndexRepository, "activate", lambda *a: (_ for _ in ()).throw(RuntimeError("합성")))
    with pytest.raises(Exception):
        build(db_conn, chroma, embedder, minute=3, force=True)
    assert VectorIndexRepository(db_conn).active()["collection"] == first.collection
    assert db_conn.execute("SELECT count(*) AS n FROM vector_indexes WHERE status = 'failed'").fetchone()["n"] == 1


def test_verification_detects_missing_chunks(db_conn, web, chroma, monkeypatch):
    run(db_conn, web)
    original = VectorStore.upsert
    monkeypatch.setattr(VectorStore, "upsert", lambda self, chunks: original(self, chunks[:-1]))
    with pytest.raises(rag_index.IndexBuildError):
        build(db_conn, chroma)
    assert VectorIndexRepository(db_conn).active() is None


@pytest.mark.parametrize("broken", ["missing", "extra", "dimension", "nan"])
def test_embedding_result_not_matching_chunks_is_rejected(db_conn, web, chroma, broken):
    """Codex 재현: 임베딩이 조각보다 적게 돌아와도 zip이 조용히 버려 빠진 색인이 활성화됐다."""
    run(db_conn, web)

    class Broken(FakeEmbedder):
        def embed_passages(self, texts):
            vectors = super().embed_passages(texts)
            if broken == "missing":
                return vectors[:-1]
            if broken == "extra":
                return [*vectors, vectors[0]]
            if broken == "dimension":
                return [v[:-1] for v in vectors]
            return [[float("nan"), *v[1:]] for v in vectors]

    with pytest.raises(rag_index.IndexBuildError):
        build(db_conn, chroma, Broken())
    assert VectorIndexRepository(db_conn).active() is None


def test_verification_compares_chunk_ids_and_per_document_counts(db_conn, web, chroma, monkeypatch):
    run(db_conn, web)
    original = VectorStore.upsert

    def swapped(self, chunks):
        # 전체 개수와 문서 집합은 같지만 조각 하나가 다른 ID로 저장된 경우
        bad = chunks[:-1] + [type(chunks[-1])(**{**chunks[-1].__dict__, "id": chunks[-1].id + "-x"})]
        original(self, bad)

    monkeypatch.setattr(VectorStore, "upsert", swapped)
    with pytest.raises(rag_index.IndexBuildError):
        build(db_conn, chroma)
    assert VectorIndexRepository(db_conn).active() is None


def test_no_documents_is_an_error(db_conn, chroma):
    with pytest.raises(rag_index.IndexBuildError):
        build(db_conn, chroma)
    assert chroma.list_collections() == []


# ── 실제 로컬 모델(있을 때만, 내려받지 않음) ─────────────────────────

BASE = Settings(_env_file=None).embedding_dir
HAS_MODEL = all((model_dir(BASE) / name).exists() for name, _ in FILES.values())
needs_model = pytest.mark.skipif(not HAS_MODEL, reason="로컬 임베딩 모델이 없어 건너뜁니다(python -m app.cli models download).")


@pytest.fixture(scope="module")
def e5():
    return E5Embedder(BASE)


@needs_model
def test_real_embedding_shape_prefix_and_meaning(e5):
    docs = e5.embed_passages(["전입신고는 이사한 날부터 14일 이내에 해야 합니다.", "생활쓰레기는 저녁 7시부터 배출합니다."])
    query = e5.embed_query("이사 후 전입신고 기한")
    for vector in [*docs, query]:
        assert len(vector) == 384 and math.isclose(sum(v * v for v in vector), 1.0, abs_tol=1e-5)
    score = lambda a, b: sum(x * y for x, y in zip(a, b))
    assert score(query, docs[0]) > score(query, docs[1]) + 0.03
    # 접두사가 다르면 다른 벡터다(query:와 passage:를 구분해 쓴다).
    assert score(e5.embed_query("전입신고"), e5.embed_passages(["전입신고"])[0]) < 0.999
    assert e5.embed(["이사 후 전입신고 기한"])[0] == query  # 결정적
    assert REVISION in MODEL_ID and MODEL_ID.endswith(":384")


@needs_model
def test_real_tokenizer_counts_prefix_and_rejects_overflow(e5):
    assert e5.tokenizer.count("전입신고", "passage") > e5.tokenizer.count("", "passage") >= 3
    with pytest.raises(TextTooLong):
        e5.embed_passages(["전입신고 안내 " * 400])
    with pytest.raises(TextTooLong):
        e5.embed_query("😀가" * 400)


@needs_model
def test_real_model_files_match_pinned_hash():
    for name, expected in FILES.values():
        assert _sha256(model_dir(BASE) / name) == expected


def test_missing_model_is_reported(tmp_path):
    with pytest.raises(EmbeddingUnavailable):
        E5Embedder(str(tmp_path))


# ── 색인 원자성·재사용 검증(H5·M1) ─────────────────────────────

def test_reuse_rejects_one_replaced_chunk_id(db_conn, web, chroma):
    """Codex 재현: 재사용 검사에서 조각 ID 하나를 다른 값으로 바꿔도 전체 수가 같으면 정상으로 봤다."""
    run(db_conn, web)
    first = build(db_conn, chroma)
    store = VectorStore(chroma, first.collection, embedding_model=MODEL_ID, create=False)
    found = store._col().get(include=["metadatas", "embeddings", "documents"])
    victim = found["ids"][0]
    store._col().delete(ids=[victim])
    store._col().add(ids=[victim + "-x"], embeddings=[found["embeddings"][0]], metadatas=[found["metadatas"][0]], documents=[found["documents"][0]])
    assert store.count() == first.chunks
    again = build(db_conn, chroma, minute=1)
    assert not again.reused and again.collection != first.collection
    assert VectorIndexRepository(db_conn).active()["collection"] == again.collection


def test_reuse_rejects_wrong_doc_version_or_bad_vector(db_conn, web, chroma):
    run(db_conn, web)
    first = build(db_conn, chroma)
    store = VectorStore(chroma, first.collection, embedding_model=MODEL_ID, create=False)
    found = store._col().get(include=["metadatas"], limit=1)
    store._col().update(ids=found["ids"], metadatas=[found["metadatas"][0] | {"doc_version": "0" * 64}])
    assert not build(db_conn, chroma, minute=2).reused


def test_document_changed_during_build_blocks_activation(db_conn, web, chroma, monkeypatch, pg_schema):
    """Codex 재현: 색인용 문서를 읽은 뒤 등록 전에 내용이 바뀌면 구버전 색인이 활성화됐다."""
    import psycopg
    from psycopg.rows import dict_row
    run(db_conn, web)
    first = build(db_conn, chroma)
    original = rag_index._verify

    def verify_then_change(*args):
        original(*args)
        with psycopg.connect(pg_schema[1], autocommit=True) as other:
            other.execute("UPDATE documents SET body = body || ' 변경', content_sha256 = repeat('2', 64) WHERE id = 'd07-dongnae-x'")

    monkeypatch.setattr(rag_index, "_verify", verify_then_change)
    with pytest.raises(rag_index.IndexBuildError):
        build(db_conn, chroma, minute=3, force=True)
    assert VectorIndexRepository(db_conn).active()["collection"] == first.collection


def test_document_withdrawn_during_build_blocks_activation(db_conn, web, chroma, monkeypatch, pg_schema):
    import psycopg
    run(db_conn, web)
    first = build(db_conn, chroma)
    original = rag_index._verify

    def verify_then_withdraw(*args):
        original(*args)
        with psycopg.connect(pg_schema[1], autocommit=True) as other:
            other.execute("UPDATE documents SET withdrawn_at = now() WHERE id = 's01-x'")

    monkeypatch.setattr(rag_index, "_verify", verify_then_withdraw)
    with pytest.raises(rag_index.IndexBuildError):
        build(db_conn, chroma, minute=4, force=True)
    assert VectorIndexRepository(db_conn).active()["collection"] == first.collection


def test_chunks_and_manifest_record_document_versions(db_conn, web, chroma):
    run(db_conn, web)
    result = build(db_conn, chroma)
    active = VectorIndexRepository(db_conn).active()
    rows = {r["id"]: r for r in DocumentRepository(db_conn).all_current()}
    manifest = active["settings"]["manifest"]
    assert {k: v["version"] for k, v in manifest.items()} == {k: rag_index.document_version(r) for k, r in rows.items()}
    stored = VectorStore(chroma, result.collection, embedding_model=MODEL_ID, create=False).chunk_metadata()
    assert all(m["doc_version"] == manifest[m["document_id"]]["version"] for m in stored.values())


def test_document_inserted_during_activation_waits_until_after_and_never_slips_in(db_conn, web, chroma, monkeypatch, pg_schema):
    """Codex 3차 재현: 마지막 FOR SHARE 조회 뒤 새 문서를 넣으면 현재 2건인데 1건만 담긴 색인이 활성화됐다.
    이제 활성화 트랜잭션이 문서 표를 잠가 삽입은 활성화가 끝난 뒤로 밀리고, 활성화 시점의 문서 집합은 색인과 같다."""
    import threading
    import time as t

    import psycopg
    run(db_conn, web)
    original = DocumentRepository.all_current
    events = {}

    def all_current_then_insert(self, *args, **kwargs):
        rows = original(self, *args, **kwargs)
        if "insert" not in events:
            def insert():
                with psycopg.connect(pg_schema[1], autocommit=True) as other:
                    other.execute("""INSERT INTO documents (id, title, provider, url, category, content_sha256, body, source_id)
                                     VALUES ('late-doc', 't', 'p', 'https://example.org/late', 'c', repeat('3', 64), 'b', 'DATA-07')""")
                events["inserted_at"] = t.monotonic()
            events["insert"] = threading.Thread(target=insert)
            events["insert"].start()
            t.sleep(0.5)  # 잠금이 없으면 이 사이에 삽입이 끝난다
            events["checked_at"] = t.monotonic()
        return rows

    monkeypatch.setattr(DocumentRepository, "all_current", all_current_then_insert)
    result = build(db_conn, chroma, force=True)
    events["insert"].join(10)
    assert events["inserted_at"] > events["checked_at"]  # 삽입은 활성화 확인 뒤에야 끝났다
    active = VectorIndexRepository(db_conn).active()
    assert active["collection"] == result.collection and active["document_count"] == 2
    monkeypatch.setattr(DocumentRepository, "all_current", original)
    again = build(db_conn, chroma, minute=5)
    assert not again.reused and VectorIndexRepository(db_conn).active()["document_count"] == 3  # 다음 실행에서 새 문서를 넣어 다시 만든다


def test_document_deleted_after_check_cannot_slip_in(db_conn, web, chroma, monkeypatch, pg_schema):
    import threading
    import time as t

    import psycopg
    run(db_conn, web)
    original = DocumentRepository.all_current
    done = {}

    def all_current_then_delete(self, *args, **kwargs):
        rows = original(self, *args, **kwargs)
        if "thread" not in done:
            def delete():
                with psycopg.connect(pg_schema[1], autocommit=True) as other:
                    other.execute("DELETE FROM documents WHERE id = 's01-x'")
                done["at"] = t.monotonic()
            done["thread"] = threading.Thread(target=delete)
            done["thread"].start()
            t.sleep(0.5)
            done["checked"] = t.monotonic()
        return rows

    monkeypatch.setattr(DocumentRepository, "all_current", all_current_then_delete)
    build(db_conn, chroma, force=True)
    done["thread"].join(10)
    assert done["at"] > done["checked"]


@pytest.mark.parametrize("tamper", ["text", "title", "url", "vector"])
def test_reuse_rejects_changed_stored_values_with_same_id_and_version(db_conn, web, chroma, tamper):
    """Codex 3차 재현: 같은 조각 ID·문서 버전을 두고 본문·제목·유한한 벡터 값을 바꿔도 기존 색인을 재사용했다."""
    run(db_conn, web)
    first = build(db_conn, chroma)
    store = VectorStore(chroma, first.collection, embedding_model=MODEL_ID, create=False)
    found = store._col().get(include=["metadatas", "embeddings", "documents"], limit=1)
    cid, meta, doc, vec = found["ids"][0], found["metadatas"][0], found["documents"][0], list(found["embeddings"][0])
    if tamper == "text":
        store._col().update(ids=[cid], documents=[doc + " 바꾼 본문"])
    elif tamper == "title":
        store._col().update(ids=[cid], metadatas=[meta | {"title": "바꾼 제목"}])
    elif tamper == "url":
        store._col().update(ids=[cid], metadatas=[meta | {"source_url": "https://example.org/evil"}])
    else:
        vec[0] = float(vec[0]) + 0.5  # 유한한 값으로만 바꾼다
        store._col().update(ids=[cid], embeddings=[vec])
    again = build(db_conn, chroma, minute=6)
    assert not again.reused and again.collection != first.collection


def test_untouched_index_is_still_reused(db_conn, web, chroma):
    run(db_conn, web)
    first = build(db_conn, chroma)
    assert build(db_conn, chroma, minute=7).reused
    assert VectorIndexRepository(db_conn).active()["settings"]["chunks"]


def test_new_index_never_embeds_unconfirmed_text_or_held_documents(db_conn, web, chroma, monkeypatch):
    from app.rights import service_body
    run(db_conn, web)
    db_conn.execute("UPDATE documents SET body = body || %s WHERE id = 's01-x'",
                    ("\n[Q&A] 합성 문답\n① 합성 질문입니다.\n<출처: 국토교통부 보도자료(2020. 07. 30.)>",))
    monkeypatch.setattr("app.rights.HELD", {"d07-dongnae-x": "합성 보류"})
    seen = []
    embedder = FakeEmbedder()
    original = embedder.embed_passages
    embedder.embed_passages = lambda texts: (seen.extend(texts), original(texts))[1]
    result = build(db_conn, chroma, embedder, force=True)
    assert result.documents == 1  # 보류 문서는 넣지 않는다
    assert not any("합성 질문입니다" in t or "국토교통부" in t for t in seen)  # 임베딩 입력에도 없다
    stored = VectorStore(chroma, result.collection, embedding_model=MODEL_ID, create=False).chunk_metadata()
    assert {m["document_id"] for m in stored.values()} == {"s01-x"}
    assert "합성 질문입니다" not in service_body(db_conn.execute("SELECT body FROM documents WHERE id='s01-x'").fetchone()["body"])
