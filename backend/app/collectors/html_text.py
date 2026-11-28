"""공식 안내 페이지 HTML → 제목·문단 구조가 있는 본문. 문구는 바꾸지 않고 태그·메뉴·버튼·숨은 설명만 뺀다(표준 라이브러리만 사용)."""
import re
import unicodedata
from dataclasses import dataclass, field
from html.parser import HTMLParser

_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
# 본문이 아닌 요소. caption·summary는 표를 읽어 주는 숨은 설명('~로 구분한 표입니다')이라 뺀다.
_SKIP = {"script", "style", "noscript", "template", "iframe", "form", "button", "select", "textarea", "nav", "header", "footer", "aside", "caption", "svg", "colgroup"}
_BLOCK = {"p", "div", "li", "ul", "ol", "dl", "dt", "dd", "table", "thead", "tbody", "tr", "section", "article", "blockquote", "h1", "h2", "h3", "h4", "h5", "h6", "br", "hr", "pre", "figure"}
_IMPLIED_END = {"li": {"li"}, "p": {"p"}, "dt": {"dt", "dd"}, "dd": {"dt", "dd"}, "tr": {"tr", "td", "th"}, "td": {"td", "th"}, "th": {"td", "th"}}


@dataclass
class Node:
    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    children: list["Node | str"] = field(default_factory=list)

    def classes(self) -> set[str]:
        return set(self.attrs.get("class", "").split())

    def walk(self):
        yield self
        for child in self.children:
            if isinstance(child, Node):
                yield from child.walk()

    def text(self) -> str:
        return "".join(c if isinstance(c, str) else c.text() for c in self.children)


class _Builder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("root")
        self._stack = [self.root]

    def handle_starttag(self, tag, attrs):
        closes = _IMPLIED_END.get(tag)
        if closes:
            for i in range(len(self._stack) - 1, 0, -1):
                if self._stack[i].tag in closes:
                    del self._stack[i:]
                    break
                if self._stack[i].tag in ("ul", "ol", "dl", "table", "div", "section", "article"):
                    break
        node = Node(tag, {k: v or "" for k, v in attrs})
        self._stack[-1].children.append(node)
        if tag not in _VOID:
            self._stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self._stack[-1].children.append(Node(tag, {k: v or "" for k, v in attrs}))

    def handle_endtag(self, tag):
        for i in range(len(self._stack) - 1, 0, -1):
            if self._stack[i].tag == tag:
                del self._stack[i:]
                break

    def handle_data(self, data):
        self._stack[-1].children.append(data)


def parse(html: str) -> Node:
    """HTML 주석은 무시된다(주석 처리된 이용 조건 표시를 실제 표시로 오인하지 않는다)."""
    builder = _Builder()
    builder.feed(html)
    builder.close()
    return builder.root


def find(root: Node, selector: str) -> Node | None:
    """'#id' 또는 '.class'. 같은 class가 겹쳐 있으면 가장 안쪽의 첫 요소를 쓴다."""
    key, name = selector[0], selector[1:]
    found = None
    for node in root.walk():
        if (key == "#" and node.attrs.get("id") == name) or (key == "." and name in node.classes()):
            if key == "#":
                return node
            if found is None or any(n is node for n in found.walk()):
                found = node
    return found


def clean_line(text: str) -> str:
    return re.sub(r"[ \t\r\n\f\v ​﻿]+", " ", unicodedata.normalize("NFC", text)).strip()


@dataclass(frozen=True)
class Line:
    text: str
    heading: int = 0  # 1~6이면 제목


def _hidden(node: Node) -> bool:
    style = node.attrs.get("style", "").replace(" ", "").lower()
    return "display:none" in style or "hidden" in node.attrs or bool(node.classes() & {"blind", "hidden", "sr-only", "skip"})


class _Lines:
    def __init__(self, drop: frozenset[str]):
        self.out: list[Line] = []
        self._buf: list[str] = []
        self._drop = drop

    def flush(self, heading: int = 0) -> None:
        text = clean_line("".join(self._buf))
        self._buf.clear()
        if text and not (self.out and self.out[-1].text == text):
            self.out.append(Line(text, heading))

    def visit(self, node: Node) -> None:
        for child in node.children:
            if isinstance(child, str):
                self._buf.append(child)
                continue
            tag = child.tag
            if tag in _SKIP or _hidden(child) or child.classes() & self._drop or child.attrs.get("id", "") in self._drop:
                continue
            if tag == "table":
                self.flush()
                self._table(child)
            elif re.fullmatch(r"h[1-6]", tag):
                self.flush()
                self.visit(child)
                self.flush(int(tag[1]))
            elif tag in _BLOCK:
                self.flush()
                self.visit(child)
                self.flush()
            else:
                self.visit(child)

    def _table(self, table: Node) -> None:
        """표는 행마다 한 줄로 만든다. 머리글이 한 줄이면 '머리글: 값'으로 붙여 어떤 값인지 잃지 않게 한다."""
        rows: list[list[tuple[str, str]]] = []
        spans: dict[int, tuple[int, str, str]] = {}
        for tr in (n for n in table.walk() if n.tag == "tr"):
            cells = [c for c in tr.children if isinstance(c, Node) and c.tag in ("td", "th")]
            row: list[tuple[str, str]] = []
            column = 0
            for cell in cells:
                while column in spans:
                    left, kind, text = spans[column]
                    row.append((kind, text))
                    spans[column] = (left - 1, kind, text)
                    if left <= 1:
                        del spans[column]
                    column += 1
                inner = _Lines(self._drop)
                inner.visit(cell)
                inner.flush()
                text = " / ".join(line.text for line in inner.out)
                for _ in range(max(1, _int(cell.attrs.get("colspan")))):
                    row.append((cell.tag, text))
                    if _int(cell.attrs.get("rowspan")) > 1:
                        spans[column] = (_int(cell.attrs.get("rowspan")) - 1, cell.tag, text)
                    column += 1
            while column in spans:
                left, kind, text = spans[column]
                row.append((kind, text))
                spans[column] = (left - 1, kind, text)
                if left <= 1:
                    del spans[column]
                column += 1
            if any(text for _, text in row):
                rows.append(row)
        header: list[str] = []
        previous_header = False
        for row in rows:
            if all(kind == "th" for kind, _ in row) and len(row) > 1:
                names = [text for _, text in row]
                # 머리글이 두 줄이면 '구분 세부'로 합친다(같은 이름의 열이 어느 구분인지 잃지 않게 한다).
                joined = previous_header and len(header) == len(names)
                header = [f"{h} {n}".strip() if joined and h != n else n for h, n in zip(header if joined else names, names)]
                previous_header = True
                continue
            previous_header = False
            parts: list[str] = []
            for i, (_, text) in enumerate(row):
                if not text or (parts and i and row[i - 1][1] == text):
                    continue  # 빈 칸과 colspan으로 되풀이된 값
                name = header[i] if len(header) == len(row) else ""
                parts.append(f"{name}: {text}" if name and name != text else text)
            line = clean_line(" | ".join(parts))
            if line and not (self.out and self.out[-1].text == line):
                self.out.append(Line(line))


def _int(value: str | None) -> int:
    return int(value) if value and value.isdigit() and 0 < int(value) <= 60 else 1


def extract_lines(node: Node, drop: frozenset[str] = frozenset()) -> list[Line]:
    """drop: 본문에서 뺄 class·id(이용 조건 표시, 만족도, 공유 버튼 등)"""
    lines = _Lines(drop)
    lines.visit(node)
    lines.flush()
    return lines.out
