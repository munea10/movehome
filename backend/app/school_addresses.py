"""도로명주소 비교에 쓰는 구·군, 도로명, 건물번호 키."""
import re
import unicodedata

from .schemas import DISTRICTS

_DISTRICT = re.compile(rf"^(?:부산광역시|부산)\s*({'|'.join(DISTRICTS)})\s*")
_ROAD = re.compile(r"(?:^|\s)(\S*?(?:로|길))\s*(\d+(?:-\d+)?)호?(?=\s|$|,|\()")
_SPLIT_ROAD = re.compile(r"(\S+(?:로|길))\s+(\d+번?(?:가|안)?길)(?=\s|\d|$)")


def address_key(address: str | None) -> tuple[str, str, str] | None:
    if not address:
        return None
    text = unicodedata.normalize("NFC", address).strip()
    text = _SPLIT_ROAD.sub(r"\1\2", re.sub(r"\([^)]*\)", " ", text))
    district = _DISTRICT.match(text)
    if district:
        road = _ROAD.search(text[district.end():])
        if road:
            return district.group(1), road.group(1), road.group(2)
    return None
