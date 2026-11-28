"""질문의 지역 판정(H4). 문자열 포함 여부가 아니라 행정구역 이름의 경계와 역할로 판단한다.

- 이름 앞이 한글이면 다른 낱말의 일부다('해운대구' 안의 '대구', '강서구' 안의 '서구', '강남구' 안의 '남구'는 세지 않는다).
- 지역 이름 뒤에 '은행·뱅크·대학교·대학·신문·방송' 등이 붙으면 기관 이름이다(부산은행, 대구은행, 서울대).
- 이름이 같은 구(중구·서구·동구·남구·북구·강서구)는 바로 앞에 다른 시·도 이름이 있으면 그 시·도의 구다('서울 중구'). 없으면 부산의 구다.
- 역할: 'A에서 B로 이사' → A 출발지, B 전입 목적지. 'A에 살고' → 현재 거주지. 그 밖의 언급은 질문 대상.
  출발지는 질문 대상이 아니다. 전입 목적지가 있으면 그것이 대상이다.
판정 결과는 서버 규칙이며 LLM 분류 결과로 바꾸지 않는다(LLM이 만든 검색 문장의 지역은 질문·확인된 이전 대화에 있는 것만 인정).
"""
import re
from dataclasses import dataclass, field

from app.schemas import DISTRICTS

BUSAN_DISTRICTS = DISTRICTS
_SHORT = {"해운대": "해운대구", "동래": "동래구", "기장": "기장군", "영도": "영도구", "사하": "사하구", "금정": "금정구", "연제": "연제구", "부산진": "부산진구"}
_METROS = {
    "서울": "서울", "인천": "인천", "대구": "대구", "대전": "대전", "광주": "광주", "울산": "울산", "세종": "세종",
    "경기": "경기", "강원": "강원", "충북": "충북", "충남": "충남", "충청": "충청", "전북": "전북", "전남": "전남", "전라": "전라",
    "경북": "경북", "경남": "경남", "경상": "경상", "제주": "제주",
}
_CITIES = (
    "수원 성남 고양 용인 부천 안산 안양 화성 평택 의정부 파주 김포 광명 시흥 남양주 하남 창원 김해 양산 거제 진주 통영 밀양 사천 "
    "포항 경주 구미 안동 천안 청주 충주 제천 전주 군산 익산 여수 순천 목포 춘천 원주 강릉 속초"
).split()
_OTHER_DISTRICTS = (
    "강남구 서초구 송파구 마포구 용산구 성동구 광진구 동대문구 중랑구 성북구 강북구 도봉구 노원구 은평구 서대문구 양천구 구로구 금천구 "
    "영등포구 동작구 관악구 강동구 종로구 미추홀구 연수구 남동구 부평구 계양구 옹진군 강화군 수성구 달서구 달성군 군위군 유성구 대덕구 광산구 울주군"
).split()
_SHARED = {"중구", "서구", "동구", "남구", "북구", "강서구"}  # 부산과 다른 광역시에 모두 있는 이름
_SUFFIX = r"(?:특별자치시|특별자치도|특별시|광역시|시|도)?"
_ORG = re.compile(r"^\s*(?:은행|뱅크|대학교|대학|대(?![가-힣])|신문|방송|교육대|지방법원|고등법원|FC|아이파크)")
_BOUNDARY = r"(?<![가-힣A-Za-z])"

# 구·군 이름을 먼저 맞춘다('부산진구'가 '부산'+'진구'로 나뉘지 않게).
_TOKEN = re.compile(
    _BOUNDARY + r"(?P<district>" + "|".join(sorted([*BUSAN_DISTRICTS, *_OTHER_DISTRICTS], key=len, reverse=True)) + ")"
    + r"|" + _BOUNDARY + r"(?P<short>" + "|".join(sorted(_SHORT, key=len, reverse=True)) + r")(?![가-힣]*구)"
    + r"|" + _BOUNDARY + r"(?P<name>부산|" + "|".join(sorted([*_METROS, *_CITIES], key=len, reverse=True)) + ")" + _SUFFIX
)
# '에서'만으로 출발지로 보지 않는다: 같은 절 안에 실제 이동 표현이 있을 때만(서울에서 부산으로 이사, 서울에서 왔어요).
_ORIGIN = re.compile(r"^\s*(?:에서|으로부터|로부터)(?=[^.?!\n]{0,30}?(?:이사|이주|전입|옮기|옮겨|옮긴|왔|오는|와서|올라|내려|떠나|이동|전학))")
# '…가 아니라', '… 말고', '… 아니고', '… 대신': 부정된 지역(정정 표현)
_NEGATED = re.compile(r"^\s*(?:이|가|은|는|이나|도)?\s*(?:아니라|아니고|아닌|말고|대신|빼고|제외)")
_DEST = re.compile(r"^\s*(?:으로|로)\s*(?:이사|전입|이주|이전|옮기|옮겨|가려|가요|갈|가는|올|오려|와|이동|발령|전학)")
_CURRENT = re.compile(r"^\s*(?:에|에서)\s*(?:살|거주|지내|생활)")


@dataclass
class Place:
    busan: bool
    district: str | None  # 부산 구·군 이름(부산 밖이면 그 지역의 구 이름일 수 있음)
    label: str
    role: str  # target | origin | destination | current | negated


@dataclass
class Regions:
    places: list[Place] = field(default_factory=list)

    @property
    def targets(self) -> list[Place]:
        dest = [p for p in self.places if p.role == "destination"]
        if dest:
            return dest
        return [p for p in self.places if p.role in ("target", "current")]

    @property
    def outside(self) -> bool:
        """질문 대상에 부산 밖 지역이 있음"""
        return any(not p.busan for p in self.targets)

    @property
    def districts(self) -> list[str]:
        """질문 대상인 부산 구·군(중복 없이 정해진 순서)"""
        found = {p.district for p in self.targets if p.busan and p.district}
        return [d for d in BUSAN_DISTRICTS if d in found]

    @property
    def mentioned(self) -> bool:
        return bool(self.targets)

    @property
    def negated(self) -> list[str]:
        """'…가 아니라', '… 말고'로 부정한 부산 구·군"""
        return [p.district for p in self.places if p.role == "negated" and p.busan and p.district]


def analyze(text: str) -> Regions:
    tokens = []
    for m in _TOKEN.finditer(text):
        after = text[m.end():m.end() + 8]
        if _ORG.match(after):
            continue  # 기관 이름(부산은행 등)
        if m.group("name"):
            tokens.append(("city", m.group("name"), m.start(), m.end()))
        elif m.group("district"):
            tokens.append(("district", m.group("district"), m.start(), m.end()))
        else:
            tokens.append(("district", _SHORT[m.group("short")], m.start(), m.end()))
    places: list[Place] = []
    i = 0
    while i < len(tokens):
        kind, name, start, end = tokens[i]
        city, district = (name, None) if kind == "city" else (None, name)
        # 시·도 바로 뒤(공백·쉼표 정도만 사이에 둔)의 구는 그 시·도의 구다.
        if kind == "city" and i + 1 < len(tokens) and tokens[i + 1][0] == "district" and re.fullmatch(r"[\s,]{0,3}", text[end:tokens[i + 1][2]]):
            district, end = tokens[i + 1][1], tokens[i + 1][3]
            i += 1
        if city is None:
            busan = district in BUSAN_DISTRICTS and district not in _OTHER_DISTRICTS
        else:
            busan = city == "부산"
            if busan and district and district not in BUSAN_DISTRICTS:
                busan = False  # '부산 강남구' 같은 존재하지 않는 조합은 부산으로 보지 않는다.
        if not busan and district in BUSAN_DISTRICTS and city is None and district not in _SHARED:
            busan = True
        after = text[end:end + 16]
        role = ("negated" if _NEGATED.match(after) else "origin" if _ORIGIN.match(after) else "destination" if _DEST.match(after)
                else "current" if _CURRENT.match(after) else "target")
        places.append(Place(busan, district if busan or district else None, text[start:end], role))
        i += 1
    # 출발지로 쓰인 시·도의 바로 뒤가 아닌 곳에 다시 나온 같은 지역은 그대로 둔다.
    return Regions(places)


def districts_in(text: str) -> list[str]:
    return analyze(text).districts


def outside_busan(text: str) -> bool:
    return analyze(text).outside
