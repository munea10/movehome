"""세대 핸드셰이크를 하는 프런트와 같은 방식으로 API 기능을 시험한다."""
from fastapi.testclient import TestClient
from httpx import Headers

from app.session_generation import GEN_HEADER
from app.sessions import generation_public


class SessionTestClient(TestClient):
    def __init__(self, app, **kwargs):
        if app.state.settings.session_cookie_secure:
            kwargs.setdefault("base_url", "https://testserver")
        super().__init__(app, **kwargs)

    def request(self, method, url, **kwargs):
        path = str(url).split("?", 1)[0]
        headers = Headers(kwargs.get("headers"))
        cookies = self.cookies
        if GEN_HEADER not in headers and path in ("/api/chat", "/api/chat/image") and method == "POST":
            if not any(name.startswith("mh_sid_") for name in cookies):
                super().request("POST", "/api/session", headers=self._generation_headers(Headers()))
            if path == "/api/chat/image":
                headers.setdefault("X-MoveHome-Conversation", "SyntheticTestConversation")
        if (GEN_HEADER not in headers and "cookie" not in headers and path == "/api/session/conditions" and method == "PUT"
                and any(name.startswith("mh_sid_") for name in cookies) and not any(name.startswith("mh_gen_") for name in cookies)):
            super().request("GET", path, headers={GEN_HEADER: "none"})
        kwargs["headers"] = self._generation_headers(headers)
        return super().request(method, url, **kwargs)

    def _generation_headers(self, headers: Headers) -> Headers:
        if GEN_HEADER not in headers:
            for name, value in reversed(list(self.cookies.items())):
                if name.startswith("mh_gen_"):
                    headers[GEN_HEADER] = generation_public(value)
                    break
        return headers
