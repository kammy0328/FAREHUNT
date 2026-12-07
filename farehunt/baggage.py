"""Checked-bag fees so LCC fares can be compared with full-service fares fairly.

Fees are per person, per one-way leg, for the first checked bag (15kg on Korean LCCs,
20kg on Peach) bought online in advance, Japan routes, from each airline's own fee table
(checked 2026-09/12). Flights *leaving Japan* are priced by the airlines in yen or dollars
("fee_jp"), converted at today's rate. The table is editable in Settings. 0 = bag included.
"""
from __future__ import annotations

import re

DEFAULT_BAG_FEES = [
    {"name": "대한항공", "aliases": ["Korean Air", "KE"], "fee": 0},
    {"name": "아시아나항공", "aliases": ["Asiana", "OZ"], "fee": 0},
    {"name": "진에어", "aliases": ["Jin Air", "LJ"], "fee": 0},
    {"name": "에어부산", "aliases": ["Air Busan", "BX"], "fee": 37000},
    {"name": "제주항공", "aliases": ["Jeju Air", "7C"], "fee": 40000, "fee_jp": "40 USD"},
    {"name": "트리니티항공", "aliases": ["티웨이항공", "티웨이", "T'way", "Tway", "TW"], "fee": 40000},
    {"name": "에어서울", "aliases": ["Air Seoul", "RS"], "fee": 40000, "fee_jp": "4000 JPY"},
    {"name": "이스타항공", "aliases": ["Eastar", "ZE"], "fee": 45000, "fee_jp": "4500 JPY"},
    {"name": "에어로케이", "aliases": ["Aero K", "RF"], "fee": 50000, "fee_jp": "5000 JPY"},
    {"name": "피치항공", "aliases": ["피치", "Peach", "MM"], "fee": 40000},
    {"name": "집에어", "aliases": ["ZIPAIR", "ZG"], "fee": 45000},
    {"name": "일본항공", "aliases": ["JAL", "Japan Airlines", "JL"], "fee": 0},
    {"name": "전일본공수", "aliases": ["ANA", "All Nippon", "NH"], "fee": 0},
]
UNKNOWN_FEE = 40000
FALLBACK_KRW = {"JPY": 9.3, "USD": 1400.0}     # only when no live rate has been fetched yet

JP_CODES = {"OSA", "TYO", "KIX", "ITM", "UKB", "NRT", "HND", "FUK", "CTS", "OKA", "NGO", "KMJ", "KOJ", "HIJ",
            "SDJ", "TAK", "MYJ", "KKJ", "OIT", "KMI", "NGS", "FSZ", "IBR", "AOJ", "KIJ", "TOY", "OKJ", "YGJ",
            "HKD", "AXT", "SHI", "ISG", "UBJ", "MMB", "KCZ", "SPK"}


def in_japan(code: str) -> bool:
    code = (code or "").upper()
    if code in JP_CODES:
        return True
    try:
        from .places import BY_CODE
        p = BY_CODE.get(code)
        return bool(p and p.country == "일본")
    except Exception:  # noqa: BLE001
        return False


def parse_money(text) -> tuple[float, str] | None:
    """'4000 JPY' / '4,000엔' / '40 USD' / '40달러' -> (amount, currency)."""
    if not text:
        return None
    t = str(text).replace(",", "").strip()
    m = re.fullmatch(r"([\d.]+)\s*(JPY|엔|円|¥|USD|달러|\$|KRW|원)?", t, re.I)
    if not m:
        return None
    cur = (m.group(2) or "KRW").upper()
    cur = {"엔": "JPY", "円": "JPY", "¥": "JPY", "달러": "USD", "$": "USD", "원": "KRW"}.get(cur, cur)
    return float(m.group(1)), cur


def to_krw(amount: float, cur: str, rates: dict | None = None) -> int:
    if cur == "KRW":
        return int(round(amount))
    per = (rates or {}).get(cur) or FALLBACK_KRW.get(cur, 1.0)
    return int(round(amount * per / 100.0) * 100)          # round to 100 won


def _row(airline: str, table: list[dict]) -> dict | None:
    a = (airline or "").strip().lower()
    if not a:
        return None
    for row in table:
        names = [row["name"], *row.get("aliases", [])]
        if any(n.lower() == a or (len(n) > 3 and n.lower() in a) for n in names if n):
            return row
    return None


def fee_for(airline: str, table: list[dict], from_japan: bool = False, rates: dict | None = None) -> tuple[int, bool]:
    """Returns (fee in won, known). from_japan: the leg leaves from a Japanese airport."""
    row = _row(airline, table)
    if not row:
        return UNKNOWN_FEE, False
    if from_japan and int(row["fee"]) > 0:
        jp = parse_money(row.get("fee_jp"))
        if jp:
            return to_krw(jp[0], jp[1], rates), True
    return int(row["fee"]), True


def bag_total(leg_airlines: list[str], fallback_airline: str, legs: int, adults: int,
              table: list[dict], leg_origins: list[str] | None = None,
              rates: dict | None = None) -> tuple[int, bool]:
    """Total bag cost for the trip. legs = 2 for round trip. leg_origins: departure airport of each leg."""
    names = [a for a in (leg_airlines or []) if a]
    if len(names) < legs:
        first = names[0] if names else (fallback_airline or "").split(",")[0]
        names = (names + [first] * legs)[:legs]
    origins = list(leg_origins or [])
    total, all_known = 0, True
    for i, n in enumerate(names[:legs]):
        f, known = fee_for(n, table, in_japan(origins[i]) if i < len(origins) else False, rates)
        total += f
        all_known &= known
    return total * max(int(adults), 1), all_known


def merge_defaults(saved: list[dict] | None) -> list[dict]:
    """Add newly known details (e.g. fees for flights leaving Japan) to a table saved by an older version,
    without touching amounts the user changed."""
    if not saved:
        import copy
        return copy.deepcopy(DEFAULT_BAG_FEES)
    out = [dict(r) for r in saved]
    have = {r["name"] for r in out}
    for d in DEFAULT_BAG_FEES:
        for r in out:
            if r["name"] == d["name"] and d.get("fee_jp") and "fee_jp" not in r:
                r["fee_jp"] = d["fee_jp"]
        if d["name"] not in have:
            out.append(dict(d))
    return out


def _jp_text(v) -> str:
    m = parse_money(v)
    if not m:
        return ""
    amt = f"{m[0]:,.0f}" if m[0] == int(m[0]) else f"{m[0]:g}"
    return {"JPY": f"{amt}엔", "USD": f"{amt}달러"}.get(m[1], f"{amt}원")


def table_to_text(table: list[dict]) -> str:
    return "\n".join(f"{r['name']} = {r['fee']}" + (f" / 일본 출발 {_jp_text(r['fee_jp'])}" if r.get("fee_jp") else "")
                     for r in table)


def text_to_table(text: str, old: list[dict]) -> list[dict]:
    aliases = {r["name"]: r.get("aliases", []) for r in old}
    out = []
    for ln in text.splitlines():
        if "=" not in ln:
            continue
        name, rest = ln.split("=", 1)
        name = name.strip()
        fee, _, jp = rest.partition("/")
        fee = fee.strip().replace(",", "").replace("원", "")
        jp = jp.replace("일본 출발", "").replace("일본출발", "").strip()
        if not name or not fee.isdigit() or (jp and not parse_money(jp)):
            raise ValueError(f"'{ln.strip()}' 형식이 맞지 않아요 (예: 에어서울 = 40000 / 일본 출발 4000엔)")
        row = {"name": name, "aliases": aliases.get(name, []), "fee": int(fee)}
        if jp:
            amt, cur = parse_money(jp)
            row["fee_jp"] = f"{amt:g} {cur}"
        out.append(row)
    return out


# ---------------------------------------------------------------- extra costs at checkout (Settings table)
PER_WORDS = {"leg": "편도당", "booking": "예약당", "all": "모든 예약"}


def fees_to_text(table: list[dict]) -> str:
    return "\n".join(f"{r['name']} = {r['fee']} {PER_WORDS.get(r.get('per'), '예약당')}" for r in table or [])


def text_to_fees(text: str) -> list[dict]:
    """'트립닷컴 = 10000 예약당' (seller's fee per person) / '제주항공 = 8000 편도당' (airline fee per flight,
    e.g. seat selection) / '카드 = 3000 모든 예약'."""
    out = []
    for ln in text.splitlines():
        ln = ln.strip()
        if not ln or ln.startswith("#"):
            continue
        if "=" not in ln:
            raise ValueError(f"'{ln}' 형식이 맞지 않아요 (예: 트립닷컴 = 10000 예약당)")
        name, rest = ln.split("=", 1)
        m = re.fullmatch(r"\s*([\d,]+)\s*원?\s*(편도당|예약당|모든 예약|모든예약)?\s*", rest)
        if not name.strip() or not m:
            raise ValueError(f"'{ln}' 형식이 맞지 않아요 (예: 트립닷컴 = 10000 예약당)")
        per = {"편도당": "leg", "모든 예약": "all", "모든예약": "all"}.get(m.group(2) or "", "booking")
        out.append({"name": name.strip(), "fee": int(m.group(1).replace(",", "")), "per": per})
    return out
