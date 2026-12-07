"""Nearby alternative airports worth comparing, with a rough one-way ground transfer cost per person (KRW).

Multi-airport cities (SEL = ICN+GMP, OSA = KIX+ITM, TYO = NRT+HND ...) are already searched as a whole;
these are separate airports a short trip away that sometimes have cheaper flights.
"""
from __future__ import annotations

_SEOUL = [{"code": "CJJ", "name": "청주", "ground": 15000, "note": "서울까지 버스 약 2시간"}]
_OSAKA = [{"code": "UKB", "name": "고베", "ground": 9000, "note": "오사카 시내까지 약 40분"}]
_TOKYO = [{"code": "IBR", "name": "이바라키", "ground": 14000, "note": "도쿄역까지 버스 약 1시간 40분"}]
_FUK = [{"code": "KKJ", "name": "기타큐슈", "ground": 14000, "note": "후쿠오카 시내까지 버스 약 1시간 30분"}]

ALT = {
    "SEL": _SEOUL, "ICN": _SEOUL, "GMP": _SEOUL,
    "KIX": _OSAKA,      # OSA searches already include Kobe (Naver: KIX, ITM, UKB)
    "TYO": _TOKYO, "NRT": _TOKYO, "HND": _TOKYO,
    "FUK": _FUK,
}


def combos(origin: str, destination: str, limit: int = 2) -> list[tuple[str, str, dict]]:
    """(origin, destination, alternative) pairs with one side swapped for a nearby airport."""
    out = []
    for alt in ALT.get((destination or "").upper(), []):
        out.append((origin, alt["code"], alt))
    for alt in ALT.get((origin or "").upper(), []):
        out.append((alt["code"], destination, alt))
    return out[:limit]
