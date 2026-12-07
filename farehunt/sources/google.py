"""Google Flights via SerpApi (https://serpapi.com/google-flights-api)."""
from __future__ import annotations

import requests

from ..config import airports_for
from .base import Offer, SourceError, make_leg
from ..airlines import parse_legroom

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


def _legroom(seg: dict):
    v = parse_legroom(seg.get("legroom", ""))
    if v is None:
        for ext in seg.get("extensions") or []:
            if "legroom" in ext.lower() or "좌석 간격" in ext or "레그룸" in ext:
                v = parse_legroom(ext)
                if v:
                    break
    return v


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
            last = legs[-1]
            leg = make_leg(
                airline=", ".join(airlines),
                flight=", ".join(f["flight_number"] for f in legs if f.get("flight_number")),
                frm=(first.get("departure_airport") or {}).get("id", ""),
                to=(last.get("arrival_airport") or {}).get("id", ""),
                dep=(first.get("departure_airport") or {}).get("time", ""),
                arr=(last.get("arrival_airport") or {}).get("time", ""),
                dur_min=it.get("total_duration"), stops=max(len(legs) - 1, 0),
                via=[(l.get("id") or "") for l in it.get("layovers") or []],
                legroom_in=_legroom(first),
                aircraft=first.get("airplane", ""),
            )
            offers.append(Offer(
                source="google",
                price=float(price),
                depart_date=depart,
                return_date=ret or "",
                airline=", ".join(airlines),
                depart_time=(first.get("departure_airport") or {}).get("time", ""),
                stops=max(len(legs) - 1, 0),
                url=url,
                agent="구글 항공편",
                extra={"leg_airlines": [airlines[0]] * (2 if ret else 1) if airlines else [],
                       "legs": [leg], "departure_token": it.get("departure_token")},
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


def return_leg(api_key, origin, dest, depart, ret, departure_token, adults=1, nonstop=False,
               outbound_hours=None, return_hours=None, currency="KRW", timeout=60) -> dict | None:
    """One extra search: the return flight that goes with a chosen outbound (used only for alerts)."""
    params = build_params(api_key, origin, dest, depart, ret, adults, nonstop,
                          outbound_hours, return_hours, currency)
    params["departure_token"] = departure_token
    try:
        data = requests.get(ENDPOINT, params=params, timeout=timeout).json()
    except Exception as e:
        raise SourceError(f"SerpApi 귀국편 조회 실패: {e}") from e
    offers, _ = parse(data, ret, "")
    if not offers:
        return None
    best = min(offers, key=lambda o: o.price)
    return best.extra["legs"][0]


def explore(api_key, departure_id, currency="KRW", timeout=60) -> list[dict]:
    """Google Travel Explore: the cheapest round trip from one airport to every destination
    (Google picks the dates). One SerpApi search returns ~100 destinations."""
    if not api_key:
        raise SourceError("SerpApi 키가 설정되지 않았어요")
    params = {"engine": "google_travel_explore", "departure_id": departure_id, "currency": currency,
              "hl": "ko", "gl": "kr", "api_key": api_key}
    try:
        r = requests.get(ENDPOINT, params=params, timeout=timeout)
        data = r.json()
    except (requests.RequestException, ValueError) as e:
        raise SourceError(f"SerpApi 탐색 실패: {e}") from e
    if data.get("error"):
        raise SourceError(f"SerpApi: {data['error']}")
    out = []
    for d in data.get("destinations") or []:
        price = d.get("flight_price")
        code = (d.get("destination_airport") or {}).get("code")
        if not price or not code:
            continue
        out.append({"code": code, "name": d.get("name", ""), "country": d.get("country", ""),
                    "price": float(price), "dep": d.get("start_date", ""), "ret": d.get("end_date", ""),
                    "stops": d.get("number_of_stops"), "airline": d.get("airline", ""),
                    "duration": d.get("flight_duration"), "link": d.get("link", "")})
    return out
