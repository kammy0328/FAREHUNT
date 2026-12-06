"""Checked-bag fees so LCC fares can be compared with full-service fares fairly.

Fees are per person, per one-way leg, for the first checked bag (15kg on Korean LCCs,
20kg on Peach) bought online in advance, Japan routes, as of autumn 2026. They change often,
so the table is editable in Settings. 0 = bag already included in the fare.
"""
from __future__ import annotations

DEFAULT_BAG_FEES = [
    {"name": "대한항공", "aliases": ["Korean Air", "KE"], "fee": 0},
    {"name": "아시아나항공", "aliases": ["Asiana", "OZ"], "fee": 0},
    {"name": "진에어", "aliases": ["Jin Air", "LJ"], "fee": 0},
    {"name": "에어부산", "aliases": ["Air Busan", "BX"], "fee": 37000},
    {"name": "제주항공", "aliases": ["Jeju Air", "7C"], "fee": 40000},
    {"name": "트리니티항공", "aliases": ["티웨이항공", "티웨이", "T'way", "Tway", "TW"], "fee": 40000},
    {"name": "에어서울", "aliases": ["Air Seoul", "RS"], "fee": 40000},
    {"name": "이스타항공", "aliases": ["Eastar", "ZE"], "fee": 45000},
    {"name": "에어로케이", "aliases": ["Aero K", "RF"], "fee": 50000},
    {"name": "피치항공", "aliases": ["피치", "Peach", "MM"], "fee": 40000},
    {"name": "집에어", "aliases": ["ZIPAIR", "ZG"], "fee": 45000},
    {"name": "일본항공", "aliases": ["JAL", "Japan Airlines", "JL"], "fee": 0},
    {"name": "전일본공수", "aliases": ["ANA", "All Nippon", "NH"], "fee": 0},
]
UNKNOWN_FEE = 40000


def fee_for(airline: str, table: list[dict]) -> tuple[int, bool]:
    """Returns (fee, known)."""
    a = (airline or "").strip().lower()
    if not a:
        return UNKNOWN_FEE, False
    for row in table:
        names = [row["name"], *row.get("aliases", [])]
        if any(n.lower() == a or (len(n) > 3 and n.lower() in a) for n in names if n):
            return int(row["fee"]), True
    return UNKNOWN_FEE, False


def bag_total(leg_airlines: list[str], fallback_airline: str, legs: int, adults: int,
              table: list[dict]) -> tuple[int, bool]:
    """Total bag cost for the trip. legs = 2 for round trip."""
    names = [a for a in (leg_airlines or []) if a]
    if len(names) < legs:
        first = names[0] if names else (fallback_airline or "").split(",")[0]
        names = (names + [first] * legs)[:legs]
    total, all_known = 0, True
    for n in names[:legs]:
        f, known = fee_for(n, table)
        total += f
        all_known &= known
    return total * max(int(adults), 1), all_known


def table_to_text(table: list[dict]) -> str:
    return "\n".join(f"{r['name']} = {r['fee']}" for r in table)


def text_to_table(text: str, old: list[dict]) -> list[dict]:
    aliases = {r["name"]: r.get("aliases", []) for r in old}
    out = []
    for ln in text.splitlines():
        if "=" not in ln:
            continue
        name, fee = ln.split("=", 1)
        name = name.strip()
        fee = fee.strip().replace(",", "").replace("원", "")
        if not name or not fee.isdigit():
            raise ValueError(f"'{ln.strip()}' 형식이 맞지 않아요 (예: 제주항공 = 40000)")
        out.append({"name": name, "aliases": aliases.get(name, []), "fee": int(fee)})
    return out
