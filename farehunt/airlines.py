"""Airline facts used for display: IATA code (flight numbers) and typical economy seat pitch.

Pitch is per airline for short-haul economy (inches), from airline/seat-map data as of late 2026. It varies
by aircraft, so it is shown as an estimate unless Google Flights reports the actual legroom of that flight.
Classification: under 30" = 좁음, 30-31" = 평균, 32"+ = 넓음 (Korean carriers range 28~34").
"""
from __future__ import annotations

import re

AIRLINES = [
    # name, aliases, IATA, (pitch_lo, pitch_hi)
    ("대한항공", ["Korean Air"], "KE", (31, 34)),
    ("아시아나항공", ["아시아나", "Asiana"], "OZ", (31, 34)),
    ("진에어", ["Jin Air"], "LJ", (29, 30)),
    ("제주항공", ["Jeju Air"], "7C", (29, 30)),
    ("트리니티항공", ["티웨이항공", "티웨이", "T'way", "Tway"], "TW", (29, 30)),
    ("에어부산", ["Air Busan"], "BX", (29, 31)),
    ("에어서울", ["Air Seoul"], "RS", (30, 32)),
    ("이스타항공", ["Eastar"], "ZE", (29, 30)),
    ("에어로케이", ["Aero K"], "RF", (28, 30)),
    ("에어프레미아", ["Air Premia"], "YP", (33, 35)),
    ("피치항공", ["피치", "Peach"], "MM", (28, 29)),
    ("집에어", ["ZIPAIR"], "ZG", (31, 32)),
    ("일본항공", ["JAL", "Japan Airlines"], "JL", (31, 33)),
    ("전일본공수", ["ANA", "All Nippon"], "NH", (31, 32)),
    ("스카이마크", ["Skymark"], "BC", (31, 31)),
    ("캐세이퍼시픽", ["Cathay"], "CX", (32, 32)),
    ("타이거에어", ["Tigerair"], "IT", (29, 30)),
    ("비엣젯항공", ["VietJet"], "VJ", (28, 29)),
    ("베트남항공", ["Vietnam Airlines"], "VN", (31, 32)),
    ("에바항공", ["EVA Air"], "BR", (32, 33)),
    ("중화항공", ["China Airlines"], "CI", (31, 32)),
]

INCH_CM = 2.54


def find(name: str):
    a = (name or "").split(",")[0].strip().lower()
    if not a:
        return None
    for row in AIRLINES:
        names = [row[0], *row[1]]
        if any(n.lower() == a or (len(n) > 3 and n.lower() in a) or (len(a) > 3 and a in n.lower()) for n in names):
            return row
    return None


def iata(name: str) -> str:
    r = find(name)
    return r[2] if r else ""


def classify(inches: float | None) -> str:
    if inches is None:
        return ""
    inches = round(inches)
    if inches < 30:
        return "좁음"
    if inches < 32:
        return "평균"
    return "넓음"


def parse_legroom(text: str) -> float | None:
    """'31 in' / '79 cm' / '평균 이하 좌석 간격(29인치)' -> inches"""
    if not text:
        return None
    m = re.search(r"(\d+(?:\.\d+)?)\s*(in|인치|\"|cm|센티)", text)
    if not m:
        return None
    v = float(m.group(1))
    return round(v / INCH_CM, 1) if m.group(2) in ("cm", "센티") else v


def pitch(leg: dict) -> dict:
    """{'inches': 31.0, 'label': '평균', 'source': 'google'|'airline'} or {} if unknown."""
    if leg.get("legroom_in"):
        return {"inches": leg["legroom_in"], "label": classify(leg["legroom_in"]), "source": "google"}
    r = find(leg.get("airline", ""))
    if not r:
        return {}
    lo, hi = r[3]
    mid = (lo + hi) / 2
    return {"inches": mid, "range": (lo, hi), "label": classify(mid), "source": "airline"}


def pitch_text(leg: dict) -> str:
    p = pitch(leg)
    if not p:
        return ""
    if p["source"] == "google":
        return f"좌석 간격 {p['label']} ({p['inches']:.0f}인치·{p['inches'] * INCH_CM:.0f}cm)"
    lo, hi = p["range"]
    rng = f"{lo}" if lo == hi else f"{lo}~{hi}"
    return f"좌석 간격 {p['label']} ({rng}인치, 항공사 기준)"
