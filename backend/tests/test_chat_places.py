"""상담의 동네·학교 기능 연결과 후속 질문(FR-002·005·007·009·015). 외부 AI·카카오를 부르지 않는다.
동네 자료는 합성 제공자(tests.test_neighborhoods), 학교는 합성 학교·역(tests.test_school_search_api의 seeded)을 쓴다."""
import pytest

from app.ai import HistoryTurn
from app.chat_places import DongIndex, DongName, RuleClassifier, place_candidates, resolve_reference
from app.main import create_app
from tests.conftest import make_settings
from tests.session_client import SessionTestClient
from tests.test_neighborhoods import DONGS, FakeFacilities, FakeStations, full_rent, sources
from tests.test_school_search_api import seeded  # noqa: F401 - 학교 합성 자료 고정 장치

CONDITIONS = {"workLocation": "합성역", "householdType": "single", "housingType": "monthly",
              "budget": {"depositMax": 1000, "monthlyRentMax": 60}, "facilities": ["cafe"]}


def index(*names) -> DongIndex:
    idx = DongIndex()
    idx._names = [DongName(f"26{i:08d}", name, district) for i, (district, name) in enumerate(names)]
    return idx


def test_dong_names_match_with_or_without_je_and_longest_first():
    idx = index(("부산진구", "범천제1동"), ("해운대구", "우제1동"), ("해운대구", "우2동"), ("중구", "중앙동"))
    assert [d.name for d in idx.find("범천1동 월세 어때")] == ["범천제1동"]
    assert [d.name for d in idx.find("해운대구 우제1동은?")] == ["우제1동"]
    assert idx.find("오늘 점심 뭐 먹지") == []


def test_reference_uses_the_last_dong_in_the_same_conversation():
    idx = index(("부산진구", "범천제1동"), ("사상구", "주례제2동"))
    history = [HistoryTurn("동네 추천해줘", "추천 동네 3곳이에요.\n1. 부산진구 범천제1동: ...\n2. 사상구 주례제2동: ...")]
    assert resolve_reference("거기 월세는 어때?", history, idx) == "부산진구 범천제1동 월세는 어때?"
    assert resolve_reference("주례2동 월세는?", history, idx) == "주례2동 월세는?"  # 이미 이름이 있으면 그대로
    assert resolve_reference("거기 월세는 어때?", [], idx) == "거기 월세는 어때?"  # 가리킬 곳이 없다


def test_rule_classifier_and_place_candidates():
    rules = RuleClassifier()
    assert rules.classify("전입신고 언제까지 해야 해?") == "settlement"
    assert rules.classify("전학 절차 알려줘") == "settlement"
    assert rules.classify("서면역 근처 초등학교 알려줘") == "school"
    assert rules.classify("해운대구 청년 월세 지원금 있어?") == "benefit"
    assert rules.classify("출퇴근하기 좋은 동네 추천해줘") == "neighborhood"
    assert rules.classify("오늘 날씨 어때?") == "other"
    assert "서면역" in place_candidates("서면역 근처 초등학교 알려줘")


@pytest.fixture
def rule_client(db_conn, pg_schema):
    db_conn.execute("""INSERT INTO data_sources (id, name, agency, usage_terms, url) VALUES
                       ('TEST-DONG', '합성 행정동', '테스트', '테스트 전용', 'https://example.org/dong')""")
    for dong in DONGS:
        db_conn.execute("""INSERT INTO admin_dongs (code, district_code, name, lat, lng, source_id, location_source_id, location_base_date,
                           location_method, sgis_code) VALUES (%s, '26350', %s, %s, %s, 'TEST-DONG', 'TEST-DONG', '2026-01-01',
                           'sgis_boundary_interior_point', '21099000')""", (dong.code, dong.name, dong.center.lat, dong.center.lng))
    app = create_app(make_settings(database_url=pg_schema[1], chat_rule_intents=True))
    rent = full_rent([(800, 50, 10), (1300, 70, 10), (900, 55, 10), (700, 40, 10), (1000, 60, 10)])
    app.state.neighborhood_sources = lambda conn: sources(rent, FakeStations({d.code: 300 + 100 * i for i, d in enumerate(DONGS)}),
                                                          FakeFacilities({"cafe": (6, 80)}))
    with SessionTestClient(app) as client:
        yield client


H = "X-MoveHome-Session"


def start(client) -> str:
    r = client.post("/api/session")
    assert r.status_code == 204
    return r.headers[H]


def ask(client, query, previous=None, sid=None):
    body = {"query": query}
    if previous:
        body |= {"conversationId": previous["conversationId"], "history": previous["_history"]}
    r = client.post("/api/chat", json=body, headers={H: sid} if sid else None)
    if r.status_code == 200:
        data = r.json()
        data["_history"] = ((previous["_history"] if previous else []) + [{"query": query, "answer": data["answer"]}])[-5:]
        r.data = data
    return r


def save(client, sid):
    assert client.put("/api/session/conditions", json=CONDITIONS, headers={H: sid}).status_code == 204


def assert_neighborhood_guide(body):
    assert body["intent"] == "neighborhood" and body["guide"] == "neighborhoods" and body["noEvidence"] is False
    assert body["answer"].startswith("직장 위치, 주거 예산, 선호 시설에 맞는 동네를 찾고 계시군요!")
    assert body["sources"] == [] and body["result"] is None and "clarify" not in body


@pytest.mark.parametrize("query", ["살기 좋은 동네 추천해줘", "보증금 500만 원에 월세 40만 원인 동네 찾아줘.", "아이 키우기 좋은 부산 동네 추천해 줘."])
def test_neighborhood_exploration_guides_to_screen_with_or_without_conditions(rule_client, query):
    """특정 동네가 없는 추천 질문: 상담에서 추천을 만들지 않고 동네 추천 화면을 안내한다. 저장한 생활 조건은 그대로다."""
    sid = start(rule_client)
    first = ask(rule_client, query, sid=sid).json()
    assert_neighborhood_guide(first)
    assert first["classifier"] == "rule"
    save(rule_client, sid)
    assert_neighborhood_guide(ask(rule_client, query, sid=sid).json())
    assert rule_client.get("/api/session/conditions", headers={H: sid}).json()["conditions"]["workLocation"] == CONDITIONS["workLocation"]


def test_named_dong_and_follow_up_reference(rule_client):
    sid = start(rule_client)
    save(rule_client, sid)
    first = ask(rule_client, f"{DONGS[0].name} 살기 어때?", sid=sid).data
    top = first["result"]["neighborhoods"][0]
    assert "guide" not in first and top["id"] == DONGS[0].code
    follow = ask(rule_client, "거기 월세는 어때?", first, sid).json()
    assert follow["intent"] == "neighborhood" and follow["noEvidence"] is False and "guide" not in follow
    [entry] = follow["result"]["neighborhoods"]
    assert entry["id"] == top["id"] and "월세 실거래 평균" in follow["answer"] and entry["rank"] == 1
    named = ask(rule_client, f"{DONGS[1].name} 월세 시세 알려줘", sid=sid).json()
    assert named["result"]["neighborhoods"][0]["id"] == DONGS[1].code
    guided = ask(rule_client, "동네 추천해줘", sid=sid).data
    assert_neighborhood_guide(guided)
    nothing = ask(rule_client, "거기 월세는 어때?", guided, sid).json()  # 안내 답에는 가리킬 동네가 없다
    assert_neighborhood_guide(nothing)


def test_settlement_without_ai_is_unavailable_not_guessed(rule_client):
    r = ask(rule_client, "전입신고는 언제까지 해야 해?")
    assert r.status_code == 503 and r.json()["code"] == "AI_UNAVAILABLE"
    other = ask(rule_client, "오늘 날씨 어때?").json()
    assert other["intent"] == "other" and other["noEvidence"] is True


def test_school_intent_lists_schools_within_2km(seeded, pg_schema):  # noqa: F811
    app = create_app(make_settings(database_url=pg_schema[1], chat_rule_intents=True))
    with SessionTestClient(app) as client:
        body = ask(client, "합성역 근처 학교 알려줘").json()
        nothing = ask(client, "학교 알려줘").json()
        elementary = ask(client, "합성역 근처 초등학교").json()
    assert body["intent"] == "school" and body["noEvidence"] is False and body["sources"]
    names = [s["name"] for s in body["result"]["schools"]]
    assert names and all(s["distanceM"] <= 2000 for s in body["result"]["schools"]) and "교육지원청" in body["answer"]
    assert nothing["clarify"] == "location" and nothing["noEvidence"] is True
    assert all(s["level"] == "elementary" for s in elementary["result"]["schools"])


def test_rule_mode_is_off_in_production_and_when_ai_exists():
    production = create_app(make_settings(app_env="production", session_cookie_secure=True, chat_rule_intents=True))
    assert production.state.chat.available is False

    class Scripted:
        def complete_json(self, *, purpose, **_):
            return {"intent": "neighborhood", "search_query": "동네 추천"}
    with_ai = create_app(make_settings(chat_rule_intents=True), ai_provider=Scripted())
    assert with_ai.state.chat._rules is None


def test_llm_intent_also_reaches_the_neighborhood_feature(db_conn, pg_schema):
    db_conn.execute("""INSERT INTO data_sources (id, name, agency, usage_terms, url) VALUES
                       ('TEST-DONG', '합성 행정동', '테스트', '테스트 전용', 'https://example.org/dong')""")

    class Scripted:
        def complete_json(self, *, purpose, **_):
            return {"intent": "neighborhood", "search_query": "동네 추천해줘"}
    app = create_app(make_settings(database_url=pg_schema[1]), ai_provider=Scripted())
    rent = full_rent([(800, 50, 10)] * 5)
    app.state.neighborhood_sources = lambda conn: sources(rent, FakeStations({d.code: 300 for d in DONGS}), FakeFacilities({"cafe": (6, 80)}))
    with SessionTestClient(app) as client:
        sid = start(client)
        save(client, sid)
        body = ask(client, "어디 살면 좋을까?", sid=sid).json()
    assert_neighborhood_guide(body)
    assert "classifier" not in body
