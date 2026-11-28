"""robots.txt 판정(RFC 9309, https://www.rfc-editor.org/rfc/rfc9309.html). 표준 라이브러리 urllib.robotparser는
규칙을 파일 순서대로 처음 맞는 것만 써서 'Allow: /' 뒤의 'Disallow: /closed'를 무시한다(Codex 재현). 그래서 직접 구현한다.

- 그룹: 연속한 user-agent 줄과 그 뒤 규칙. 크롤러의 제품 토큰(User-Agent의 첫 낱말, '/' 앞)과 대소문자 무시로 같은 그룹을
  모두 합쳐 쓴다. 없으면 '*' 그룹들. 둘 다 없으면 모두 허용(2.2.1).
- 규칙: 가장 길게(옥텟 수) 맞는 규칙을 따른다. 같은 길이의 allow·disallow가 맞으면 allow(2.2.2 '덜 제한적인 규칙').
  '*'는 0개 이상의 문자, 끝의 '$'는 경로 끝. 비교 전 경로와 규칙을 같은 방식으로 퍼센트 인코딩해 맞춘다(2.2.2).
  빈 disallow는 아무것도 막지 않는다. /robots.txt 자체는 항상 허용(2.2.2).
- 응답(2.3.1): 2xx면 해석. 4xx(401·403 제외, 404·410 등)는 '없음'으로 보고 모두 허용.
  401·403은 RFC상 허용할 수 있지만 접근 제한 의사로 보고 수집하지 않는다(더 보수적). 429·5xx·연결 실패는 모두 금지.
  2xx라도 robots 형식이 아닌 안내 페이지(HTML 등, user-agent 줄 없음)는 금지로 본다(보안 장비 차단 안내).
"""
import re
from dataclasses import dataclass, field
from urllib.parse import quote, unquote, urlsplit

_UNRESERVED = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
_HEX = re.compile(r"[0-9A-Fa-f]{2}")


def _normalize(value: str) -> str:
    """RFC 9309 2.2.2: 퍼센트 인코딩된 비예약 문자만 풀고, 예약 문자(%2F·%2A·%24 등)는 인코딩된 채(대문자) 둔다.
    UTF-8 비ASCII 문자는 퍼센트 인코딩한다. 그래서 '/private%2Fmanual'과 '/private/manual'은 다른 경로이고,
    '%2A'는 와일드카드가 아니라 글자 그대로의 '*'를 인코딩한 것이다."""
    out: list[str] = []
    i = 0
    while i < len(value):
        ch = value[i]
        if ch == "%" and _HEX.fullmatch(value[i + 1:i + 3]):
            decoded = chr(int(value[i + 1:i + 3], 16))
            out.append(decoded if decoded in _UNRESERVED else "%" + value[i + 1:i + 3].upper())
            i += 3
            continue
        out.append("".join(f"%{b:02X}" for b in ch.encode("utf-8")) if ord(ch) > 0x7F else ch)
        i += 1
    return "".join(out)


def product_token(user_agent: str) -> str:
    token = re.split(r"[/\s]", user_agent.strip(), maxsplit=1)[0]
    return token.lower() or "*"


@dataclass
class _Group:
    agents: list[str] = field(default_factory=list)
    rules: list[tuple[bool, str]] = field(default_factory=list)


@dataclass
class Robots:
    groups: list[_Group]
    allow_all: bool = False
    deny_all: bool = False

    @classmethod
    def parse(cls, text: str) -> "Robots":
        groups: list[_Group] = []
        current: _Group | None = None
        last_was_agent = False
        for raw in text.splitlines():
            line = raw.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            key, value = (part.strip() for part in line.split(":", 1))
            key = key.lower()
            if key == "user-agent":
                if current is None or not last_was_agent:
                    current = _Group()
                    groups.append(current)
                current.agents.append(value.lower())
                last_was_agent = True
            elif key in ("allow", "disallow") and current is not None:
                last_was_agent = False
                if value:
                    current.rules.append((key == "allow", _normalize(value)))
            else:
                last_was_agent = False if key in ("allow", "disallow") else last_was_agent
        return cls(groups)

    @classmethod
    def allowing(cls) -> "Robots":
        return cls([], allow_all=True)

    @classmethod
    def denying(cls) -> "Robots":
        return cls([], deny_all=True)

    def rules_for(self, user_agent: str) -> list[tuple[bool, str]]:
        token = product_token(user_agent)
        matched = [g for g in self.groups if token in g.agents]
        if not matched:
            matched = [g for g in self.groups if "*" in g.agents]
        return [rule for g in matched for rule in g.rules]

    def allowed(self, user_agent: str, url: str) -> bool:
        if self.deny_all:
            return False
        if self.allow_all:
            return True
        parts = urlsplit(url)
        path = _normalize(parts.path or "/") + (f"?{_normalize(parts.query)}" if parts.query else "")
        if parts.path == "/robots.txt":
            return True
        best: tuple[int, bool] | None = None
        for allow, pattern in self.rules_for(user_agent):
            if _matches(pattern, path):
                length = len(pattern.encode())
                if best is None or length > best[0] or (length == best[0] and allow):
                    best = (length, allow)
        return True if best is None else best[1]


def _matches(pattern: str, path: str) -> bool:
    anchored = pattern.endswith("$")
    body = pattern[:-1] if anchored else pattern
    regex = "".join(".*" if ch == "*" else re.escape(ch) for ch in body)
    return re.match(regex + ("$" if anchored else ""), path) is not None


def from_response(status: int, text: str) -> Robots:
    if 200 <= status < 300:
        if not re.search(r"^\s*user-agent\s*:", text, re.I | re.M):
            return Robots.denying()  # robots.txt가 아닌 안내 페이지
        return Robots.parse(text)
    if status in (401, 403):
        return Robots.denying()
    if 400 <= status < 500 and status != 429:
        return Robots.allowing()
    return Robots.denying()
