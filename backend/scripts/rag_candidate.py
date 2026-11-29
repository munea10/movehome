"""정착·혜택 RAG 후보 색인 점검(내부 검증 전용, 운영 전환 도구 아님). backend 폴더에서 실행한다.

    .venv/Scripts/python.exe scripts/rag_candidate.py check [--keep]

하는 일(외부 API 호출 없음, 실제 개인정보 없음)
1. 테스트 DB(TEST_DATABASE_URL)에 임시 스키마를 만들고 마이그레이션 0001~최신을 적용한다(끝나면 스키마를 지운다).
2. 개발 DB의 정착 문서(documents)와 시연 DB의 DATA-01 혜택을 **읽기 전용 트랜잭션**으로 읽어 그 임시 스키마에만 복사한다.
3. 임시 로컬 Chroma 폴더(운영 Chroma 서버와 분리)에 후보 색인을 만든다.
   - 정착: 기존 색인 규칙(rag_index.build_index)으로, rights.usable()을 통과한 문서만(이용 승인 근거가 없는 문서는 임베딩하지 않는다).
   - 혜택: benefit_rag.build_index(별도 컬렉션·scope=benefits).
4. 로컬 검색 평가(eval/rag_30.json, 답변 평가가 아님)와 합성 LLM 상담 경로(실제 제공자 호출 없음)를 확인한다.
기존 개발 DB·시연 DB·운영 Chroma 컬렉션(벡터 231개)·vector_indexes는 바꾸지 않는다. 접속 문자열·비밀번호는 출력하지 않는다.
"""
import importlib.util
import json
import os
import secrets
import shutil
import sys
import tempfile
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
os.chdir(BACKEND)

import psycopg  # noqa: E402
from psycopg.rows import dict_row  # noqa: E402

READ_ONLY = "-c default_transaction_read_only=on"


def env_value(path: Path, key: str) -> str | None:
    if not path.exists():
        return None
    for line in path.read_text(encoding="utf-8").splitlines():
        k, sep, v = line.partition("=")
        if sep and k.strip() == key:
            return v.strip() or None
    return None


def _demo():
    spec = importlib.util.spec_from_file_location("demo_script", BACKEND / "scripts" / "demo.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _copy(src: psycopg.Connection, dst: psycopg.Connection, table: str, where: str = "") -> int:
    cols_src = [r["column_name"] for r in src.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_schema = current_schema() AND table_name = %s ORDER BY ordinal_position",
        (table,))]
    cols_dst = {r["column_name"] for r in dst.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_schema = current_schema() AND table_name = %s", (table,))}
    cols = [c for c in cols_src if c in cols_dst]
    rows = src.execute(f"SELECT {', '.join(cols)} FROM {table} {where}").fetchall()
    with dst.cursor() as cur:
        for row in rows:
            cur.execute(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))}) ON CONFLICT DO NOTHING",
                        [json.dumps(row[c], ensure_ascii=False) if isinstance(row[c], (dict, list)) and c not in ("age_groups", "household_types")
                         else row[c] for c in cols])
    return len(rows)


class ScriptedAI:
    """합성 LLM(실제 제공자 아님). 의도는 낱말 규칙으로, 정착 답변은 가장 앞의 인용 단위 1개를 고른다. 보낸 내용을 기록한다."""

    def __init__(self):
        self.calls = []

    def complete_json(self, *, purpose, model, messages, schema, max_tokens, deadline, validate=lambda _: True, scope=None, precheck=None,
                      transmit=None):
        from app.ai import AIError
        from app.cancel import Cancelled
        if scope is not None:
            try:
                scope.check()
            except Cancelled as exc:
                raise AIError("cancelled" if exc.reason == "cancelled" else "timeout") from None
        if precheck is not None:
            precheck()
        payload = json.loads(messages[1]["content"])
        if transmit is not None:
            with transmit():
                self.calls.append((purpose, payload))
        else:
            self.calls.append((purpose, payload))
        if purpose == "intent":
            q = payload["question"]
            intent = "benefit" if any(w in q for w in ("혜택", "지원금", "축하금", "복비", "지원 받")) else "settlement"
            value = {"intent": intent, "search_query": q}
        else:
            # 질문 낱말(2자 이상)이 든 첫 인용 단위만 고른다(실제 LLM의 판단을 흉내 낸 것일 뿐 품질 평가가 아니다)
            words = [w for w in payload["question"].replace("?", " ").split() if len(w) >= 2]
            units = [u["id"] for d in payload["documents"] for s in d["sections"] for u in s["units"] if any(w[:2] in u["text"] for w in words)]
            value = {"answerable": bool(units), "units": units[:1]}
        if not validate(value):
            raise AIError("bad_response")
        return value


def check(keep: bool) -> int:
    from app import benefit_rag, rag_index, rights
    from app.chat import districts_in
    from app.config import Settings
    from app.db.migrate import migrate
    from app.embeddings import MODEL_ID, E5Embedder
    from app.vector_store import RAGRetriever, VectorStore, connect_chroma

    dev_url, test_url = env_value(BACKEND / ".env", "DATABASE_URL"), env_value(BACKEND / ".env", "TEST_DATABASE_URL")
    if not dev_url or not test_url:
        print("backend/.env의 DATABASE_URL·TEST_DATABASE_URL이 필요합니다(값은 표시하지 않음).")
        return 2
    demo = _demo()
    schema = f"t_rag_{secrets.token_hex(4)}"
    folder = Path(tempfile.mkdtemp(prefix="movehome-rag-candidate-"))
    scoped = f"{test_url}{'&' if '?' in test_url else '?'}options=-csearch_path%3D{schema}"
    with psycopg.connect(test_url, autocommit=True) as admin:
        admin.execute(f'CREATE SCHEMA "{schema}"')
    try:
        with psycopg.connect(scoped, autocommit=True, row_factory=dict_row) as conn:
            migrate(conn)
            with psycopg.connect(dev_url, row_factory=dict_row, options=READ_ONLY, connect_timeout=5) as dev:
                assert dev.info.dbname == "movehome"
                docs = _copy(dev, conn, "documents")
            with demo.demo_conn(read_only=True) as demo_conn:
                bens = _copy(demo_conn, conn, "benefits", "WHERE source_id = 'DATA-01'")
                src = demo_conn.execute("SELECT base_date, collected_at FROM data_sources WHERE id = 'DATA-01'").fetchone()
                conn.execute("UPDATE data_sources SET base_date = %s, collected_at = %s WHERE id = 'DATA-01'", (src["base_date"], src["collected_at"]))
            print(f"임시 스키마에 복사: 정착 문서 {docs}건(개발 DB 읽기 전용), DATA-01 혜택 {bens}건(시연 DB 읽기 전용)")

            current = rag_index.DocumentRepository(conn).list_active()
            status = Counter("보류(HELD)" if d["id"] in rights.HELD else "사람 확인 대기" if d["id"] in rights.LICENSE_PENDING else "사용 가능"
                             for d in current if not rights.usable(d["id"], d.get("content_sha256"), url=d.get("url"), license=d.get("license")))
            print("색인 제외:", dict(status) or "없음")

            client = connect_chroma(host=None, port=0, persist_dir=str(folder))
            embedder = E5Embedder(".local/models")
            t = time.monotonic()
            result = rag_index.build_index(conn, client, embedder, now=datetime.now(), prefix="movehome_candidate_settlement")
            print(f"정착 후보 색인 {result.collection}: 문서 {result.documents}건·조각 {result.chunks}개·최대 {result.max_tokens}토큰, "
                  f"{time.monotonic() - t:.0f}초 (임시 폴더·임시 스키마의 vector_indexes에만 기록)")
            t = time.monotonic()
            ben_name, ben_chunks = benefit_rag.build_index(conn, client, embedder, now=datetime.now())
            print(f"혜택 후보 색인 {ben_name}: 조각 {ben_chunks}개, {time.monotonic() - t:.0f}초")

            # 로컬 검색 평가(답변 평가 아님)
            store = VectorStore(client, result.collection, embedding_model=MODEL_ID, create=False)
            s = Settings(_env_file=None)
            retriever = RAGRetriever(store, embedder, top_k=s.rag_top_k, min_score=s.rag_min_score)
            items = json.loads((BACKEND / "eval" / "rag_30.json").read_text(encoding="utf-8"))["items"]
            usable_ids = {d["id"] for d in rag_index.servable(current)}
            reachable = [i for i in items if any(u.startswith(tuple(i["expected"])) for u in usable_ids)]
            found = 0
            for item in reachable:
                hits = retriever.retrieve(item["q"], districts=districts_in(item["q"])).hits
                ok = any(h.document_id.startswith(tuple(item["expected"])) for h in hits)
                found += ok
                if not ok:
                    print("  빠짐:", item["q"], [(h.title, round(h.score, 3)) for h in hits][:2])
            unreachable = [i for i in items if i not in reachable]
            wrong = sum(1 for i in unreachable if retriever.retrieve(i["q"], districts=districts_in(i["q"])).hits)
            print(f"검색 포함률(후보 색인, top {s.rag_top_k}, 기준 {s.rag_min_score}): 승인 문서가 정답인 {len(reachable)}문항 중 {found}문항 · "
                  f"정답 문서가 색인에서 빠진 {len(unreachable)}문항 중 다른 문서가 검색된 문항 {wrong}개(근거 없음이어야 안전)")

        # 합성 LLM 상담 경로(실제 제공자 호출 없음)
        from app.main import create_app
        from tests.session_client import SessionTestClient as TestClient  # 프런트와 같은 세션·세대 절차
        settings = Settings(_env_file=None, app_env="development", database_url=scoped, chroma_host=None, chroma_persist_dir=str(folder),
                            benefit_collection=ben_name, groq_api_key="synthetic-not-a-key", image_analysis_enabled=False,
                            kakao_local_enabled=False, admin_enabled=False, scheduler_enabled=False)
        ai = ScriptedAI()
        phone = "010-1234-5678"  # 가상 번호
        cases = [
            ("새 집으로 옮긴 뒤 전입신고는 어디에서 해요?", "settlement-answer"),
            (f"전입신고 할 때 제 번호 {phone} 도 써야 하나요?", "settlement-masked"),
            ("서구에서 폐형광등은 어디에 버리나요?", "settlement-unapproved-doc"),
            ("화성 이주 비자 발급 절차 알려줘", "settlement-no-evidence"),
            ("해운대구 출산 축하금 혜택 있어요?", "benefit-clarify"),
            ("해운대구 32세 부부 출산 축하금 혜택 있어요?", "benefit"),
            ("부산진구 27세 1인 가구 복비 지원 받을 수 있어요?", "benefit"),
            (f"해운대구 32세 부부 출산 축하금 혜택, 연락처 {phone}", "benefit-masked"),
            ("해운대구 32세 부부 우주여행 지원금 혜택", "benefit-no-evidence"),
        ]
        with TestClient(create_app(settings, ai_provider=ai)) as api:
            for q, kind in cases:
                before = len(ai.calls)
                r = api.post("/api/chat", json={"query": q}, headers={"Origin": "http://localhost:5173"})
                body = r.json()
                sent = json.dumps([c[1] for c in ai.calls[before:]], ensure_ascii=False)
                srcs = [x["title"][:24] for x in body.get("sources", [])]
                ans = (body.get("answer") or "")
                print(f"  [{kind}] {r.status_code} intent={body.get('intent')} noEvidence={body.get('noEvidence')} clarify={body.get('clarify')} 출처={srcs} "
                      f"답변 번호 원문={'있음' if phone in ans else '없음'} "
                      f"외부로 보낸 내용에 번호 원문={'있음' if phone in sent else '없음'} 생성 호출={sum(1 for c in ai.calls[before:] if c[0] != 'intent')}")
        print("합성 LLM 호출 수(실제 제공자 아님):", Counter(c[0] for c in ai.calls))
        return 0
    finally:
        from tests.conftest import release_chroma
        release_chroma()
        with psycopg.connect(test_url, autocommit=True) as admin:
            admin.execute(f'DROP SCHEMA "{schema}" CASCADE')
        if keep:
            print("임시 색인 폴더를 남겼습니다:", folder)
        else:
            import gc
            gc.collect()
            for _ in range(5):  # Windows는 Chroma 파일 잠금이 늦게 풀린다
                shutil.rmtree(folder, ignore_errors=True)
                if not folder.exists():
                    break
                time.sleep(1)
            if folder.exists():
                print("임시 색인 폴더가 아직 남아 있습니다(Windows 파일 잠금, 프로세스가 끝나면 보통 풀린다). 남아 있으면 직접 지워 주세요:", folder)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if len(sys.argv) < 2 or sys.argv[1] != "check":
        print(__doc__)
        return 2
    try:
        return check("--keep" in sys.argv)
    except psycopg.Error as exc:
        print(f"DB 오류({type(exc).__name__})", file=sys.stderr)  # 원문에 접속 정보가 섞일 수 있어 종류만
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
