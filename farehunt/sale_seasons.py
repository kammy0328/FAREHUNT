"""Airline sale seasons: known recurring LCC sales (seed) + sales the app itself sees over time.

Seed (public reports, 2026): Jin Air's 진마켓 opened 2025-02-17, 2025-07-21, 2026-01-26, 2026-07-13;
Jeju Air 찜특가, Air Busan FLY&SALE and Eastar Super Star Festa each ran once in Jan-Feb and once in July 2026.
Every new sale notice / community post naming an airline is recorded and refines the prediction.
"""
from __future__ import annotations

import datetime as dt
import re

from . import airlines

SEED = {
    "진에어": {"name": "진마켓", "dates": ["2025-02-17", "2025-07-21", "2026-01-26", "2026-07-13"]},
    "제주항공": {"name": "찜특가", "windows": [(1, 10, 2, 28), (7, 1, 7, 31)]},
    "에어부산": {"name": "FLY&SALE", "windows": [(1, 10, 2, 28), (7, 1, 7, 31)]},
    "이스타항공": {"name": "슈퍼 스타 페스타", "windows": [(1, 10, 2, 28), (7, 1, 7, 31)]},
}
SALE_WORDS = re.compile(r"(특가|세일|sale|할인|프로모션|진마켓|찜|플라이앤세일|페스타|セール)", re.I)
LEAD_DAYS = 7            # start watching a week before an expected sale
SPAN_DAYS = 10           # a learned sale date covers about ten days


def airline_in(text: str) -> str | None:
    """Canonical airline name mentioned in a sale text, if any."""
    if not SALE_WORDS.search(text or ""):
        return None
    low = text.lower()
    for name, aliases, _iata, _p in airlines.AIRLINES:
        for alias in [name] + list(aliases):
            if alias and len(alias) >= 2 and alias.lower() in low:
                return name
    return None


def _windows_for(airline: str, learned: list[float], today: dt.date) -> list[tuple[dt.date, dt.date, str]]:
    """Expected sale windows this year and next, from the seed and from recorded sale dates (yearly)."""
    out = []
    seed = SEED.get(airline, {})
    label = seed.get("name", "세일")
    dates = [dt.date.fromisoformat(d) for d in seed.get("dates", [])]
    dates += [dt.date.fromtimestamp(t) for t in learned]
    for y in (today.year, today.year + 1):
        for d in dates:
            try:
                s = d.replace(year=y)
            except ValueError:
                s = d.replace(year=y, day=28)
            out.append((s - dt.timedelta(days=3), s + dt.timedelta(days=SPAN_DAYS), label))
        for m1, d1, m2, d2 in seed.get("windows", []):
            out.append((dt.date(y, m1, d1), dt.date(y, m2, d2), label))
    return sorted(out)


def status(airline: str, learned: list[float], today: dt.date | None = None) -> dict | None:
    """{'active': bool, 'soon': bool, 'start', 'end', 'label'} for the nearest window, or None."""
    today = today or dt.date.today()
    for s, e, label in _windows_for(airline, learned, today):
        if e < today:
            continue
        return {"active": s <= today <= e, "soon": s - dt.timedelta(days=LEAD_DAYS) <= today < s,
                "start": s.isoformat(), "end": e.isoformat(), "label": label}
    return None


def known_airlines(learned_by_airline: dict) -> list[str]:
    return sorted(set(SEED) | set(learned_by_airline))
