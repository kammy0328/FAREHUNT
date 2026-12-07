"""Deal communities: error fares are usually spotted by people first, within minutes.

Each feed is an RSS/Atom feed or a board's list page. New posts whose title mentions a watched route
(both ends, or one end plus a fare-ish word) are reported right away and trigger that watch.
"""
from __future__ import annotations

import hashlib
import html as _html
import re
import xml.etree.ElementTree as ET

import requests

from . import places
from .sources.base import UA, SourceError

class Blocked(SourceError):
    """The site refuses automated access. That is respected: the feed is paused, not retried around."""


DEFAULT_FEEDS = [
    {"name": "Fly4free", "url": "https://www.fly4free.com/feed/", "enabled": True},
    {"name": "뽐뿌게시판", "url": "https://www.ppomppu.co.kr/rss.php?id=ppomppu", "enabled": True},
    {"name": "해외뽐뿌", "url": "https://www.ppomppu.co.kr/rss.php?id=ppomppu4", "enabled": True},
    {"name": "클리앙 알뜰구매", "url": "https://www.clien.net/service/board/jirum", "enabled": True},
]

# extra names people use in posts, by city code
ALIASES = {
    "SEL": ["seoul", "서울", "인천", "김포", "icn", "gmp", "incheon", "korea", "한국"],
    "ICN": ["seoul", "서울", "인천", "icn", "incheon"],
    "GMP": ["서울", "김포", "gmp", "gimpo"],
    "OSA": ["osaka", "오사카", "간사이", "kansai", "kix", "itm", "大阪"],
    "KIX": ["osaka", "오사카", "간사이", "kansai", "kix"],
    "TYO": ["tokyo", "도쿄", "나리타", "하네다", "nrt", "hnd", "東京"],
    "FUK": ["fukuoka", "후쿠오카", "fuk", "福岡"],
    "CTS": ["sapporo", "삿포로", "cts", "札幌"],
    "OKA": ["okinawa", "오키나와", "oka", "沖縄"],
    "PUS": ["busan", "부산", "김해", "pus"],
}
FLIGHTY_W = re.compile(r"(항공|비행|왕복|편도|항공권|티켓|직항|경유|출발|도착|노선|공항|flight|fare|round.?trip|one.?way|"
                       r"airline|airfare|nonstop|airport|\bto\b)", re.I)
FAREISH = re.compile(r"(원|₩|\$|usd|krw|jpy|¥|특가|항공|왕복|편도|fare|round.?trip|one.?way|flight|에러|오류)", re.I)
URGENT = re.compile(r"(error fare|mistake fare|glitch|에러\s?페어|에러\s?운임|오류\s?운임|오발권|가격\s?오류)", re.I)


def terms_for(code: str) -> set[str]:
    code = (code or "").upper()
    t = {code.lower()}
    t |= set(ALIASES.get(code, []))
    p = places.BY_CODE.get(code)
    if p:
        t |= {p.name.split()[0].lower(), p.en.lower()}
    return {x for x in t if len(x) >= 2}


# a Korean place name glued to other Korean text is usually a brand ("서울우유", "부산어묵"), unless what
# follows is a travel word ("서울출발", "오사카행", "인천공항")
_KO_OK_AFTER = ("출발", "발", "행", "에서", "에", "왕복", "편도", "공항", "노선", "직항", "경유", "도착", "으로", "로", "까지", "간")


def _hit(text: str, terms: set[str]) -> bool:
    for t in terms:
        if re.fullmatch(r"[a-z]{3}", t):            # airport codes only as whole words
            if re.search(rf"\b{t}\b", text):
                return True
            continue
        if re.fullmatch(r"[a-z .]+", t):            # English names as words ("osaka", not "osakana")
            if re.search(rf"\b{re.escape(t)}\b", text):
                return True
            continue
        for m in re.finditer(re.escape(t), text):
            nxt = text[m.end():m.end() + 3]
            if not nxt or not re.match(r"[가-힣]", nxt) or nxt.startswith(_KO_OK_AFTER):
                return True
    return False


def match(title: str, watches: list[dict]) -> list[dict]:
    text = title.lower()
    out = []
    for w in watches:
        if not w.get("enabled"):
            continue
        a, b = _hit(text, terms_for(w["origin"])), _hit(text, terms_for(w["destination"]))
        flighty = FLIGHTY_W.search(text)
        # both ends named, or one end plus clear flight words and a price ("우유 21,600원" is not a flight)
        if (a and b and (flighty or FAREISH.search(text))) or \
                ((a or b) and flighty and FAREISH.search(text) and not _only_country(text, w)):
            out.append(w)
    return out


def _only_country(text: str, w) -> bool:
    """'korea'/'한국' alone is too vague to count as the Seoul end."""
    specific = (terms_for(w["origin"]) | terms_for(w["destination"])) - {"korea", "한국"}
    return not _hit(text, specific)


def is_urgent(title: str) -> bool:
    return bool(URGENT.search(title))


def item_id(item: dict) -> str:
    return hashlib.sha1((item.get("link") or item["title"]).encode("utf-8", "ignore")).hexdigest()[:16]


def _clean(s: str) -> str:
    s = re.sub(r"<[^>]+>", "", s or "")
    return re.sub(r"\s+", " ", _html.unescape(s)).strip()


def parse(content: bytes, url: str) -> list[dict]:
    head = content[:400].lower()
    if b"<rss" in head or b"<feed" in head or b"<?xml" in head:
        try:
            root = ET.fromstring(content)
        except ET.ParseError:
            root = None
        if root is not None:
            items = []
            for it in root.iter():
                tag = it.tag.split("}")[-1]
                if tag not in ("item", "entry"):
                    continue
                title = link = ""
                for c in it:
                    ct = c.tag.split("}")[-1]
                    if ct == "title":
                        title = _clean(c.text or "")
                    elif ct == "link":
                        link = (c.text or c.get("href") or "").strip()
                if title:
                    items.append({"title": title, "link": link})
            return items
    # board list page: links to posts of the same board
    text = content.decode("utf-8", "ignore")
    path = re.sub(r"^https?://[^/]+", "", url).rstrip("/")
    items, seen = [], set()
    for href, body in re.findall(r'<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', text, re.S):
        if path and path not in href:
            continue
        t = _clean(body)
        if len(t) < 8 or href in seen or not re.search(r"/\d{4,}", href):
            continue
        seen.add(href)
        link = href if href.startswith("http") else re.match(r"^https?://[^/]+", url).group(0) + href
        items.append({"title": t, "link": link})
    return items


def fetch(url: str, timeout: int = 20) -> list[dict]:
    try:
        r = requests.get(url, timeout=timeout, headers={"User-Agent": UA, "Accept-Language": "ko,en;q=0.8"})
    except requests.RequestException as e:
        raise SourceError(f"연결 실패: {e}") from e
    if r.status_code in (401, 403, 429):
        raise Blocked(f"HTTP {r.status_code}")
    if r.status_code != 200:
        raise SourceError(f"HTTP {r.status_code}")
    items = parse(r.content, url)
    if not items:
        raise SourceError("글 목록을 읽지 못했어요")
    return items


ORIGIN_TERMS = {
    "KR": ["seoul", "서울", "인천", "김포", "icn", "gmp", "incheon", "korea", "한국발"],
    "JP": ["japan", "일본", "tokyo", "도쿄", "osaka", "오사카", "간사이", "fukuoka", "후쿠오카", "nagoya", "나고야",
           "sapporo", "삿포로", "okinawa", "오키나와", "nrt", "hnd", "kix", "東京", "大阪", "日本"],
}
FLIGHTY = re.compile(r"(항공|비행|왕복|편도|항공권|티켓|flight|fare|round.?trip|one.?way|airline|airfare|nonstop|직항)", re.I)


def match_origin(title: str, regions=("KR", "JP")) -> str | None:
    """A cheap flight leaving Korea (Seoul) or Japan, to anywhere: returns the region it matched."""
    text = title.lower()
    if not (FLIGHTY.search(text) and FAREISH.search(text)):
        return None
    for reg in regions:
        if _hit(text, set(ORIGIN_TERMS.get(reg, []))):
            return reg
    return None
