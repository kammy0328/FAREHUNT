"""Value score: price adjusted for things that make a flight worse or better than its price says.

Lower score = better deal. The cheapest flight stays the headline price; this only picks a
'가성비 추천' when a slightly dearer flight is clearly nicer (nonstop, roomier seats, shorter, safer seller).
"""
from __future__ import annotations

from . import airlines

STOP_PENALTY = 30000          # per extra stop
HOUR_PENALTY = 7000           # per hour slower than the fastest option on the same leg
PITCH_ADJ = {"좁음": 10000, "평균": 0, "넓음": -10000}
LOW_RATED_SELLER = 15000
SELF_TRANSFER = 40000
MAX_EXTRA = 0.15              # never recommend more than 15% (or 30,000원) above the cheapest


def _legs(o) -> list[dict]:
    return (o.get("legs") if isinstance(o, dict) else o.extra.get("legs")) or []


def _get(o, k, default=None):
    if isinstance(o, dict):
        return o.get(k, default)
    return o.extra.get(k, default)


def _price(o):
    return o["price"] if isinstance(o, dict) else o.price


def score(o, fastest: list[float]) -> tuple[float, list[str], list[str]]:
    s, pros, cons = _price(o), [], []
    for i, leg in enumerate(_legs(o)):
        st = int(leg.get("stops") or 0)
        if st:
            s += STOP_PENALTY * st
            cons.append("경유")
        dur = leg.get("dur_min")
        if dur and i < len(fastest) and fastest[i]:
            s += HOUR_PENALTY * max(0, dur - fastest[i]) / 60
        p = airlines.pitch(leg)
        if p:
            s += PITCH_ADJ.get(p["label"], 0)
            if p["label"] == "넓음":
                pros.append("좌석 넓음")
            elif p["label"] == "좁음":
                cons.append("좌석 좁음")
    if _get(o, "agent_low"):
        s += LOW_RATED_SELLER
        cons.append("판매처 평점 낮음")
    if _get(o, "self_transfer"):
        s += SELF_TRANSFER
        cons.append("자체 환승")
    if _legs(o) and all(not int(l.get("stops") or 0) for l in _legs(o)):
        pros.append("직항")
    return s, list(dict.fromkeys(pros)), list(dict.fromkeys(cons))


def fastest_by_leg(offers) -> list[float]:
    out: list[float] = []
    for o in offers:
        for i, leg in enumerate(_legs(o)):
            d = leg.get("dur_min")
            if not d:
                continue
            if i >= len(out):
                out.append(d)
            else:
                out[i] = min(out[i], d)
    return out


def pick(offers) -> dict | None:
    """Best value option if it is not the cheapest one and costs at most a little more."""
    if len(offers) < 2:
        return None
    fast = fastest_by_leg(offers)
    cheapest = min(offers, key=_price)
    scored = sorted(((score(o, fast), o) for o in offers), key=lambda x: x[0][0])
    (s_best, pros, _), best = scored[0]
    if best is cheapest:
        return None
    extra = _price(best) - _price(cheapest)
    if extra > max(_price(cheapest) * MAX_EXTRA, 30000):
        return None
    s_cheap, cheap_pros, cheap_cons = score(cheapest, fast)
    if s_cheap - s_best < 5000:          # not meaningfully better
        return None
    why = [p for p in pros if p not in cheap_pros] or pros
    return {"offer": best, "price": _price(best), "extra": extra, "why": why[:3], "cheapest_cons": cheap_cons[:3]}
