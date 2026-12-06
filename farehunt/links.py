"""Round-trip search links for the booking sites (so a one-way calendar hit still opens a round trip)."""
from __future__ import annotations

from urllib.parse import quote

from .config import CITY_AIRPORTS
from .sources import naver


def _sky_code(code: str) -> str:
    code = code.strip().upper()
    # multi-airport cities use Skyscanner's "any airport" code: SEL -> sela, OSA -> osaa
    if "," in CITY_AIRPORTS.get(code, ""):
        return (code + "a").lower()
    return code.lower()


def skyscanner(origin, dest, depart, ret="", adults=1) -> str:
    d = depart.replace("-", "")[2:]
    path = f"{_sky_code(origin)}/{_sky_code(dest)}/{d}/"
    if ret:
        path += f"{ret.replace('-', '')[2:]}/"
    return (f"https://www.skyscanner.co.kr/transport/flights/{path}"
            f"?adultsv2={int(adults)}&cabinclass=economy&rtn={1 if ret else 0}")


def google(origin, dest, depart, ret="", adults=1) -> str:
    q = f"Flights from {origin} to {dest} on {depart}" + (f" through {ret}" if ret else " one way")
    return f"https://www.google.com/travel/flights?q={quote(q)}&hl=ko&curr=KRW"


def naver_url(origin, dest, depart, ret="", adults=1) -> str:
    return naver.build_url(origin, dest, depart, ret, adults)


def all_links(origin, dest, depart, ret="", adults=1) -> dict[str, str]:
    return {
        "스카이스캐너": skyscanner(origin, dest, depart, ret, adults),
        "네이버": naver_url(origin, dest, depart, ret, adults),
        "구글": google(origin, dest, depart, ret, adults),
    }
