"""Cities / airports for the origin-destination picker, with Korean initial-consonant (초성) search.

code: what the app stores and sends to the sources. Multi-airport cities use a city code (SEL, OSA, TYO ...);
config.CITY_AIRPORTS maps those to airports for Google Flights.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Place:
    code: str
    name: str          # Korean city name
    en: str
    country: str       # Korean country name
    airports: str = ""  # human description, e.g. "인천·김포"
    popular: bool = False

    @property
    def label(self) -> str:
        return f"{self.name} ({self.code})"

    @property
    def detail(self) -> str:
        a = f" · {self.airports}" if self.airports else ""
        return f"{self.country}{a}"


_P = Place
PLACES: list[Place] = [
    # 한국
    _P("SEL", "서울", "Seoul", "한국", "인천·김포 모든 공항", True),
    _P("ICN", "서울 인천", "Incheon", "한국", "인천국제공항"),
    _P("GMP", "서울 김포", "Gimpo", "한국", "김포국제공항"),
    _P("PUS", "부산", "Busan", "한국", "김해국제공항", True),
    _P("CJU", "제주", "Jeju", "한국", "제주국제공항", True),
    _P("TAE", "대구", "Daegu", "한국", "대구국제공항"),
    _P("CJJ", "청주", "Cheongju", "한국", "청주국제공항"),
    _P("MWX", "무안", "Muan", "한국", "무안국제공항"),
    _P("KWJ", "광주", "Gwangju", "한국", "광주공항"),
    _P("YNY", "양양", "Yangyang", "한국", "양양국제공항"),
    _P("RSU", "여수", "Yeosu", "한국", "여수공항"),
    _P("USN", "울산", "Ulsan", "한국", "울산공항"),
    _P("KPO", "포항경주", "Pohang", "한국", "포항경주공항"),
    # 일본
    _P("TYO", "도쿄", "Tokyo", "일본", "나리타·하네다 모든 공항", True),
    _P("NRT", "도쿄 나리타", "Narita", "일본", "나리타국제공항"),
    _P("HND", "도쿄 하네다", "Haneda", "일본", "하네다공항"),
    _P("OSA", "오사카", "Osaka", "일본", "간사이·이타미 모든 공항", True),
    _P("KIX", "오사카 간사이", "Kansai", "일본", "간사이국제공항"),
    _P("FUK", "후쿠오카", "Fukuoka", "일본", "후쿠오카공항", True),
    _P("CTS", "삿포로", "Sapporo", "일본", "신치토세공항", True),
    _P("OKA", "오키나와", "Okinawa", "일본", "나하공항", True),
    _P("NGO", "나고야", "Nagoya", "일본", "주부국제공항", True),
    _P("KKJ", "기타큐슈", "Kitakyushu", "일본", "기타큐슈공항"),
    _P("HIJ", "히로시마", "Hiroshima", "일본", "히로시마공항"),
    _P("MYJ", "마쓰야마", "Matsuyama", "일본", "마쓰야마공항"),
    _P("TAK", "다카마쓰", "Takamatsu", "일본", "다카마쓰공항"),
    _P("KOJ", "가고시마", "Kagoshima", "일본", "가고시마공항"),
    _P("KMJ", "구마모토", "Kumamoto", "일본", "구마모토공항"),
    _P("NGS", "나가사키", "Nagasaki", "일본", "나가사키공항"),
    _P("OIT", "오이타", "Oita", "일본", "오이타공항"),
    _P("KMI", "미야자키", "Miyazaki", "일본", "미야자키공항"),
    _P("FSZ", "시즈오카", "Shizuoka", "일본", "시즈오카공항"),
    _P("SDJ", "센다이", "Sendai", "일본", "센다이공항"),
    _P("KIJ", "니가타", "Niigata", "일본", "니가타공항"),
    _P("KMQ", "고마쓰", "Komatsu", "일본", "고마쓰공항 (가나자와)"),
    _P("TOY", "도야마", "Toyama", "일본", "도야마공항"),
    _P("OKJ", "오카야마", "Okayama", "일본", "오카야마공항"),
    _P("YGJ", "요나고", "Yonago", "일본", "요나고공항"),
    _P("AOJ", "아오모리", "Aomori", "일본", "아오모리공항"),
    _P("HKD", "하코다테", "Hakodate", "일본", "하코다테공항"),
    _P("ISG", "이시가키", "Ishigaki", "일본", "이시가키공항"),
    # 중화권
    _P("TPE", "타이베이", "Taipei", "대만", "타오위안·쑹산 모든 공항", True),
    _P("KHH", "가오슝", "Kaohsiung", "대만", "가오슝국제공항"),
    _P("RMQ", "타이중", "Taichung", "대만", "타이중국제공항"),
    _P("HKG", "홍콩", "Hong Kong", "홍콩", "홍콩국제공항", True),
    _P("MFM", "마카오", "Macau", "마카오", "마카오국제공항"),
    _P("SHA", "상하이", "Shanghai", "중국", "푸둥·훙차오 모든 공항", True),
    _P("BJS", "베이징", "Beijing", "중국", "서우두·다싱 모든 공항"),
    _P("TAO", "칭다오", "Qingdao", "중국", "칭다오공항"),
    _P("CAN", "광저우", "Guangzhou", "중국", "바이윈공항"),
    _P("SZX", "선전", "Shenzhen", "중국", "바오안공항"),
    _P("DLC", "다롄", "Dalian", "중국", "다롄공항"),
    _P("YNJ", "옌지", "Yanji", "중국", "옌지공항"),
    _P("SHE", "선양", "Shenyang", "중국", "선양공항"),
    _P("HRB", "하얼빈", "Harbin", "중국", "하얼빈공항"),
    _P("XIY", "시안", "Xi'an", "중국", "셴양공항"),
    _P("HGH", "항저우", "Hangzhou", "중국", "샤오산공항"),
    _P("DYG", "장자제", "Zhangjiajie", "중국", "장자제공항"),
    _P("SYX", "싼야", "Sanya", "중국", "싼야공항 (하이난)"),
    # 동남아
    _P("BKK", "방콕", "Bangkok", "태국", "수완나품·돈므앙 모든 공항", True),
    _P("CNX", "치앙마이", "Chiang Mai", "태국", "치앙마이공항"),
    _P("HKT", "푸껫", "Phuket", "태국", "푸껫공항"),
    _P("DAD", "다낭", "Da Nang", "베트남", "다낭국제공항", True),
    _P("HAN", "하노이", "Hanoi", "베트남", "노이바이공항"),
    _P("SGN", "호찌민", "Ho Chi Minh", "베트남", "떤선녓공항"),
    _P("CXR", "나트랑", "Nha Trang", "베트남", "깜란공항", True),
    _P("PQC", "푸꾸옥", "Phu Quoc", "베트남", "푸꾸옥공항"),
    _P("DLI", "달랏", "Da Lat", "베트남", "리엔크엉공항"),
    _P("MNL", "마닐라", "Manila", "필리핀", "니노이아키노공항"),
    _P("CEB", "세부", "Cebu", "필리핀", "막탄세부공항", True),
    _P("CRK", "클락", "Clark", "필리핀", "클락공항"),
    _P("MPH", "보라카이", "Boracay", "필리핀", "카티클란공항"),
    _P("TAG", "보홀", "Bohol", "필리핀", "팡라오공항"),
    _P("SIN", "싱가포르", "Singapore", "싱가포르", "창이공항", True),
    _P("KUL", "쿠알라룸푸르", "Kuala Lumpur", "말레이시아", "쿠알라룸푸르공항"),
    _P("BKI", "코타키나발루", "Kota Kinabalu", "말레이시아", "코타키나발루공항"),
    _P("DPS", "발리", "Bali", "인도네시아", "응우라라이공항", True),
    _P("CGK", "자카르타", "Jakarta", "인도네시아", "수카르노하타공항"),
    _P("VTE", "비엔티안", "Vientiane", "라오스", "왓타이공항"),
    _P("UBN", "울란바토르", "Ulaanbaatar", "몽골", "칭기즈칸공항"),
    # 미주·대양주
    _P("GUM", "괌", "Guam", "미국", "괌국제공항", True),
    _P("SPN", "사이판", "Saipan", "미국", "사이판국제공항"),
    _P("HNL", "호놀룰루", "Honolulu", "미국", "하와이 호놀룰루공항"),
    _P("LAX", "로스앤젤레스", "Los Angeles", "미국", "LA 국제공항"),
    _P("SFO", "샌프란시스코", "San Francisco", "미국", "샌프란시스코공항"),
    _P("NYC", "뉴욕", "New York", "미국", "JFK·뉴어크·라과디아 모든 공항"),
    _P("SEA", "시애틀", "Seattle", "미국", "시애틀타코마공항"),
    _P("LAS", "라스베이거스", "Las Vegas", "미국", "해리리드공항"),
    _P("YVR", "밴쿠버", "Vancouver", "캐나다", "밴쿠버공항"),
    _P("YYZ", "토론토", "Toronto", "캐나다", "피어슨공항"),
    _P("SYD", "시드니", "Sydney", "호주", "시드니공항"),
    _P("MEL", "멜버른", "Melbourne", "호주", "멜버른공항"),
    _P("BNE", "브리즈번", "Brisbane", "호주", "브리즈번공항"),
    _P("AKL", "오클랜드", "Auckland", "뉴질랜드", "오클랜드공항"),
    # 유럽·중동·기타
    _P("LON", "런던", "London", "영국", "히스로 등 모든 공항"),
    _P("PAR", "파리", "Paris", "프랑스", "샤를드골·오를리 모든 공항"),
    _P("FCO", "로마", "Rome", "이탈리아", "피우미치노공항"),
    _P("MXP", "밀라노", "Milan", "이탈리아", "말펜사공항"),
    _P("FRA", "프랑크푸르트", "Frankfurt", "독일", "프랑크푸르트공항"),
    _P("MUC", "뮌헨", "Munich", "독일", "뮌헨공항"),
    _P("BCN", "바르셀로나", "Barcelona", "스페인", "엘프라트공항"),
    _P("MAD", "마드리드", "Madrid", "스페인", "바라하스공항"),
    _P("PRG", "프라하", "Prague", "체코", "프라하공항"),
    _P("VIE", "빈", "Vienna", "오스트리아", "빈공항"),
    _P("ZRH", "취리히", "Zurich", "스위스", "취리히공항"),
    _P("AMS", "암스테르담", "Amsterdam", "네덜란드", "스히폴공항"),
    _P("HEL", "헬싱키", "Helsinki", "핀란드", "반타공항"),
    _P("BUD", "부다페스트", "Budapest", "헝가리", "부다페스트공항"),
    _P("IST", "이스탄불", "Istanbul", "튀르키예", "이스탄불공항"),
    _P("DXB", "두바이", "Dubai", "아랍에미리트", "두바이국제공항"),
    _P("MLE", "몰디브", "Maldives", "몰디브", "벨라나공항"),
    _P("DEL", "델리", "Delhi", "인도", "인디라간디공항"),
    _P("VVO", "블라디보스토크", "Vladivostok", "러시아", "블라디보스토크공항"),
    _P("ALA", "알마티", "Almaty", "카자흐스탄", "알마티공항"),
    _P("TAS", "타슈켄트", "Tashkent", "우즈베키스탄", "타슈켄트공항"),
]

BY_CODE = {p.code: p for p in PLACES}
POPULAR = [p for p in PLACES if p.popular]


def countries() -> list[str]:
    seen = []
    for p in PLACES:
        if p.country not in seen:
            seen.append(p.country)
    return seen


def in_country(country: str) -> list[Place]:
    return [p for p in PLACES if p.country == country]


# ---------------------------------------------------------------- 초성 search
CHOSEONG = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ"
JAMO = set(CHOSEONG)


def initial(ch: str) -> str:
    o = ord(ch)
    if 0xAC00 <= o <= 0xD7A3:
        return CHOSEONG[(o - 0xAC00) // 588]
    return ch


def _char_match(q: str, t: str) -> bool:
    return q == t or (q in JAMO and initial(t) == q)


def fuzzy_find(query: str, text: str) -> int:
    """Index where query matches text (each query consonant may stand for a whole syllable), -1 if not."""
    q = query.replace(" ", "")
    t = text.replace(" ", "")
    if not q:
        return 0
    for i in range(len(t) - len(q) + 1):
        if all(_char_match(q[k], t[i + k]) for k in range(len(q))):
            return i
    return -1


def search(query: str, limit: int = 8) -> list[Place]:
    q = query.strip()
    if not q:
        return POPULAR[:limit]
    ql = q.lower()
    scored = []
    for idx, p in enumerate(PLACES):
        cands = []
        if p.code.lower() == ql:
            cands.append(0)
        i = fuzzy_find(q, p.name)
        if i == 0:
            cands.append(1)
        elif i > 0:
            cands.append(3)
        if p.en.lower().startswith(ql):
            cands.append(2)
        elif ql in p.en.lower() or ql in p.code.lower():
            cands.append(4)
        if fuzzy_find(q, p.country) == 0:   # country name (or its 초성) -> all its cities
            cands.append(2.5)
        if fuzzy_find(q, p.airports) >= 0:
            cands.append(6)
        score = min(cands) if cands else None
        if score is not None:
            scored.append((score, 0 if p.popular else 1, idx, p))
    scored.sort(key=lambda x: x[:3])
    return [s[3] for s in scored[:limit]]


def describe(code: str) -> str:
    p = BY_CODE.get((code or "").upper())
    return f"{p.name} ({p.code})" if p else (code or "")
