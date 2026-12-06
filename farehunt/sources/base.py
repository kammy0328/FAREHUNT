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


def passes_time_filter(o: Offer, outbound_after: int | None, return_after: int | None) -> bool:
    if outbound_after is not None:
        h = hour_of(o.depart_time)
        if h is not None and h < outbound_after:
            return False
    if return_after is not None and o.return_date:
        h = hour_of(o.return_time)
        if h is not None and h < return_after:
            return False
    return True
