"""공식 명세 형식을 따르는 로컬 테스트 서버(합성 데이터, 실제 공공데이터 아님). 외부 네트워크를 쓰지 않는다."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

LIST, DETAIL, CONDITION = "serviceList", "serviceDetail", "supportConditions"
KEY = "synthetic+key/for-test=="


def item(service_id, agency="부산광역시", **fields):
    return {
        "서비스ID": service_id, "서비스명": f"합성 서비스 {service_id}", "소관기관명": agency, "소관기관유형": "합성유형", "사용자구분": "개인",
        "서비스목적요약": "합성 목적", "지원대상": f"합성 대상 {service_id}", "선정기준": None, "지원내용": f"합성 내용 {service_id}",
        "신청방법": "방문 신청||온라인 신청", "신청기한": "상시신청", "상세조회URL": f"https://www.example.org/svc/{service_id}",
        "전화문의": "합성과/000-000-0000", "수정일시": "20261101093000",
    } | fields


def detail(source, **fields):
    """상세 행. 실제 자료처럼 목록과 같은 항목은 같은 값이고 모든 항목 이름이 있다."""
    same = {k: source.get(k) for k in ("서비스ID", "서비스명", "소관기관명", "지원대상", "선정기준", "지원내용", "신청방법", "신청기한", "수정일시")}
    return same | {"서비스목적": None, "구비서류": "해당없음", "문의처": source.get("전화문의"), "온라인신청사이트URL": None} | fields


CONDITION_FIELDS = ("JA0110", "JA0111", "JA0301", "JA0302", "JA0303", "JA0322", *(f"JA04{n}" for n in ("01", "02", "03", "04", "10", "11", "12", "13", "14")))


def condition(service_id, **fields):
    """지원조건 행. 값을 주지 않으면 실제 자료에서 가장 많은 '제한 없음'(0~120세, 모든 가구)이다."""
    row = {"서비스ID": service_id} | dict.fromkeys(CONDITION_FIELDS)
    return row | (fields or {"JA0110": 0, "JA0111": 120, "JA0410": "Y"})


class FakeOdcloud:
    def __init__(self):
        self.data = {LIST: [], DETAIL: [], CONDITION: []}
        self.faults = []  # (경로, 페이지, 함수(handler) → 응답을 직접 보냄) 한 번씩 쓰고 버린다.
        self.requests = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, status, body, content_type="application/json"):
                raw = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                parts = urlsplit(self.path)
                name, query = parts.path.rsplit("/", 1)[-1], parse_qs(parts.query)
                page, per_page = int(query["page"][0]), int(query["perPage"][0])
                fake.requests.append((name, page))
                for fault in fake.faults:
                    if fault[0] == name and fault[1] == page:
                        fake.faults.remove(fault)
                        fault[2](self)
                        return
                if query.get("serviceKey") != [KEY]:
                    self.reply(401, {"code": -4, "msg": "합성 인증 오류"})
                    return
                rows = fake.data[name]
                self.reply(200, page_body(rows, page, per_page))

        class Server(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request, client_address):
                pass  # 클라이언트가 시간 초과로 끊은 연결

        self.server = Server(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/api"
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()

    def fill(self, items, details=(), conditions=()):
        """세 목록을 같은 ID로 채운다. details·conditions에는 바꿀 값만 준다."""
        changed = {row["서비스ID"]: row for row in details}
        flags = {row["서비스ID"]: {k: v for k, v in row.items() if k != "서비스ID"} for row in conditions}
        self.data = {
            LIST: [dict(i) for i in items],
            DETAIL: [detail(i, **changed.get(i["서비스ID"], {})) for i in items],
            CONDITION: [condition(i["서비스ID"], **flags.get(i["서비스ID"], {})) for i in items],
        }

    def drop(self, service_id, *names):
        """일부 목록에서만 행을 뺀다(응답 형식은 정상)."""
        for name in names:
            self.data[name] = [row for row in self.data[name] if row["서비스ID"] != service_id]

    def fail(self, name, page, action, times=1):
        self.faults += [(name, page, action) for _ in range(times)]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def page_body(rows, page, per_page):
    data = rows[(page - 1) * per_page : page * per_page]
    return {"page": page, "perPage": per_page, "totalCount": len(rows), "currentCount": len(data), "matchCount": len(rows), "data": data}


def status(code, body=None):
    return lambda h: h.reply(code, {"code": -1, "msg": "합성 오류"} if body is None else body)


def raw(body, code=200):
    return lambda h: h.reply(code, body, "text/xml")


def slow(seconds):
    def action(h):
        time.sleep(seconds)
        h.reply(200, {})
    return action


def redirect(url):
    def action(h):
        h.send_response(302)
        h.send_header("Location", url)
        h.send_header("Content-Length", "0")
        h.end_headers()
    return action
