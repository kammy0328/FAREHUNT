from __future__ import annotations

from dataclasses import dataclass, field, asdict

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


class SourceError(Exception):
    """A source failed (bad key, quota, blocked, layout change...)."""


@dataclass
class Offer:
    source: str
    price: float
    depart_date: str
    return_date: str = ""
    airline: str = ""
    depart_time: str = ""      # "YYYY-MM-DD HH:MM" local
    return_time: str = ""
    stops: int | None = None
    url: str = ""
    agent: str = ""
    extra: dict = field(default_factory=dict)

    def to_dict(self):
        return asdict(self)


def hour_of(ts: str) -> int | None:
    """'2027-02-11T18:30:00' / '2027-02-11 18:30' -> 18"""
    if not ts:
        return None
    t = ts.replace("T", " ")
    try:
        return int(t.split(" ")[1][:2])
    except (IndexError, ValueError):
        return None


def in_range(hour: int | None, rng) -> bool:
    """rng = [from, to] inclusive hours (to=16 means up to 16:59). None/empty = any."""
    if hour is None or not rng:
        return True
    a, b = int(rng[0]), int(rng[1])
    return a <= hour <= b if a <= b else (hour >= a or hour <= b)  # overnight range e.g. [22, 2]


def passes_time_filter(o: Offer, outbound_hours=None, return_hours=None) -> bool:
    if not in_range(hour_of(o.depart_time), outbound_hours):
        return False
    if o.return_date and not in_range(hour_of(o.return_time), return_hours):
        return False
    return True


def norm_time(t: str) -> str:
    """'2027-02-07T07:40:00' / '2027-02-07 07:40' -> '2027-02-07 07:40'"""
    return (t or "").replace("T", " ")[:16]


def make_leg(airline="", flight="", frm="", to="", dep="", arr="", dur_min=None, stops=0, via=None,
             legroom_in=None, aircraft="") -> dict:
    return {"airline": airline or "", "flight": flight or "", "from": frm or "", "to": to or "",
            "dep": norm_time(dep), "arr": norm_time(arr), "dur_min": dur_min, "stops": stops or 0,
            "via": via or [], "legroom_in": legroom_in, "aircraft": aircraft or ""}
