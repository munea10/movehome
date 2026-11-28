"""국토교통부 실거래가(RTMS) 아파트 전월세 형식의 로컬 XML 테스트 서버(합성 데이터, 실제 공공데이터 아님). 외부 네트워크를 쓰지 않는다."""
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
from xml.sax.saxutils import escape

KEY = "synthetic+rent/key=="


def item(lawd="26110", ymd="202610", day=5, dong="합성동1가", apt="합성아파트", deposit="30,000", monthly="0", area="84.97",
         floor="7", **extra):
    """원천 1행(모든 값은 원문 문자열). extra로 항목을 바꾸거나(None이면 항목 삭제) 추가한다."""
    # 공식 기술문서 항목(필수 8개 + 선택). 값은 합성이다.
    row = {
        "aptNm": apt, "aptSeq": f"{lawd}-0001", "buildYear": "2005", "contractTerm": "26.11~28.11", "contractType": "신규",
        "dealDay": str(day), "dealMonth": str(int(ymd[4:])), "dealYear": ymd[:4], "deposit": deposit, "excluUseAr": area,
        "floor": floor, "jibun": "1-1", "monthlyRent": monthly, "preDeposit": "", "preMonthlyRent": "", "roadnm": "합성로",
        "roadnmbonbun": "00010", "roadnmbubun": "00000", "roadnmcd": "0000001", "roadnmseq": "01", "roadnmbcd": "0",
        "roadnmsggcd": lawd, "sggCd": lawd, "umdNm": dong, "useRRRight": "",
    }
    for key, value in extra.items():
        if value is None:
            row.pop(key, None)
        else:
            row[key] = value
    return row


def items_xml(rows) -> str:
    return "".join("<item>" + "".join(f"<{k}>{escape(v)}</{k}>" for k, v in r.items()) + "</item>" for r in rows)


def page_xml(rows, page, per_page, total=None, code="000", msg="OK", num_rows=None, page_no=None) -> bytes:
    data = rows[(page - 1) * per_page : page * per_page]
    total = len(rows) if total is None else total
    body = (
        f"<body><items>{items_xml(data)}</items><numOfRows>{per_page if num_rows is None else num_rows}</numOfRows>"
        f"<pageNo>{page if page_no is None else page_no}</pageNo><totalCount>{total}</totalCount></body>"
    )
    return (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><response><header><resultCode>{code}</resultCode>'
            f"<resultMsg>{msg}</resultMsg></header>{body}</response>").encode()


def gateway_xml(reason: str, message: str = "SYNTHETIC_ERROR") -> bytes:
    return (f'<?xml version="1.0" encoding="UTF-8"?><OpenAPI_ServiceResponse><cmmMsgHeader><errMsg>SERVICE ERROR</errMsg>'
            f"<returnAuthMsg>{message}</returnAuthMsg><returnReasonCode>{reason}</returnReasonCode></cmmMsgHeader>"
            f"</OpenAPI_ServiceResponse>").encode()


class FakeRtms:
    def __init__(self):
        self.data: dict[tuple[str, str], list[dict]] = {}
        self.faults = []  # (lawd, ymd, page, 함수(handler)) 한 번씩 쓰고 버린다. lawd·ymd가 None이면 모든 단위.
        self.requests: list[tuple[str, str, int, int]] = []
        self.max_rows = None  # 서버가 페이지 크기를 줄이는 경우
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, status, body: bytes, content_type="application/xml;charset=UTF-8"):
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                query = parse_qs(urlsplit(self.path).query)
                lawd, ymd = query["LAWD_CD"][0], query["DEAL_YMD"][0]
                page, rows = int(query["pageNo"][0]), int(query["numOfRows"][0])
                fake.requests.append((lawd, ymd, page, rows))
                for fault in fake.faults:
                    if fault[0] in (None, lawd) and fault[1] in (None, ymd) and fault[2] == page:
                        fake.faults.remove(fault)
                        fault[3](self)
                        return
                if query.get("serviceKey") != [KEY]:
                    self.reply(200, gateway_xml("30", "SERVICE_KEY_IS_NOT_REGISTERED_ERROR"))
                    return
                size = min(rows, fake.max_rows or rows)
                self.reply(200, page_xml(fake.data.get((lawd, ymd), []), page, size))

        class Server(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request, client_address):
                pass

        self.server = Server(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/1613000/RTMSDataSvcAptRent/getRTMSDataSvcAptRent"
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()

    def fail(self, lawd, ymd, page, action, times=1):
        self.faults += [(lawd, ymd, page, action) for _ in range(times)]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def respond(body: bytes, status: int = 200):
    return lambda h: h.reply(status, body)
