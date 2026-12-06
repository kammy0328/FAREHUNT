"""Google Flights via SerpApi (https://serpapi.com/google-flights-api)."""
from __future__ import annotations

import requests

from ..config import airports_for
from .base import Offer, SourceError

ENDPOINT = "https://serpapi.com/search.json"


def build_params(api_key, origin, dest, depart, ret, adults=1, nonstop=False,
                 outbound_hours=None, return_hours=None, currency="KRW"):
    p = {
        "engine": "google_flights",
        "api_key": api_key,
        "departure_id": airports_for(origin),
        "arrival_id": airports_for(dest),
        "outbound_date": depart,
        "type": 1 if ret else 2,
        "currency": currency,
        "hl": "ko",
        "gl": "kr",
        "adults": adults,
        "sort_by": 2,  # price
    }
    if ret:
        p["return_date"] = ret
    if nonstop:
        p["stops"] = 1
    if outbound_hours:
        p["outbound_times"] = f"{int(outbound_hours[0])},{int(outbound_hours[1])}"
    if ret and return_hours:
        p["return_times"] = f"{int(return_hours[0])},{int(return_hours[1])}"
    return p


def parse(data: dict, depart: str, ret: str) -> tuple[list[Offer], dict]:
    err = data.get("error")
    if err:
        if "hasn't returned any results" in err or "no results" in err.lower():
            return [], {}
        raise SourceError(f"SerpApi: {err}")
    url = (data.get("search_metadata") or {}).get("google_flights_url", "")
    offers = []
    for group in ("best_flights", "other_flights"):
        for it in data.get(group) or []:
            price = it.get("price")
            legs = it.get("flights") or []
            if not price or not legs:
                continue
            first = legs[0]
            airlines = []
            for leg in legs:
                a = leg.get("airline")
                if a and a not in airlines:
                    airlines.append(a)
            offers.append(Offer(
                source="google",
                price=float(price),
                depart_date=depart,
                return_date=ret or "",
                airline=", ".join(airlines),
                depart_time=(first.get("departure_airport") or {}).get("time", ""),
                stops=max(len(legs) - 1, 0),
                url=url,
                agent="Google 항공편",
                extra={"leg_airlines": [airlines[0]] * (2 if ret else 1) if airlines else []},
            ))
    insights = data.get("price_insights") or {}
    return offers, insights


def search(api_key, origin, dest, depart, ret="", adults=1, nonstop=False,
           outbound_hours=None, return_hours=None, currency="KRW", timeout=60):
    if not api_key:
        raise SourceError("SerpApi 키가 설정되지 않았어요")
    params = build_params(api_key, origin, dest, depart, ret, adults, nonstop,
                          outbound_hours, return_hours, currency)
    try:
        r = requests.get(ENDPOINT, params=params, timeout=timeout)
    except requests.RequestException as e:
        raise SourceError(f"SerpApi 연결 실패: {e}") from e
    try:
        data = r.json()
    except ValueError:
        raise SourceError(f"SerpApi 응답 오류 (HTTP {r.status_code})")
    if r.status_code >= 400 and not data.get("error"):
        raise SourceError(f"SerpApi HTTP {r.status_code}")
    return parse(data, depart, ret)


def account_info(api_key):
    r = requests.get("https://serpapi.com/account.json", params={"api_key": api_key}, timeout=20)
    data = r.json()
    if "error" in data:
        raise SourceError(data["error"])
    return data
