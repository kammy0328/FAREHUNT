"""Skyscanner via an Apify actor (default: topapi~skyscanner-scraper).

Skyscanner lists every booking site per itinerary (Trip.com, Expedia, airline direct ...),
so this one source covers most OTAs.
"""
from __future__ import annotations

import requests

from .base import Offer, SourceError, make_leg
from ..airlines import iata as airline_iata

API = "https://api.apify.com/v2/acts/{actor}/run-sync-get-dataset-items"


def run_actor(token, actor, payload, timeout=300, memory_mb=1024):
    if not token:
        raise SourceError("Apify 토큰이 설정되지 않았어요")
    url = API.format(actor=actor.replace("/", "~"))
    try:
        r = requests.post(url, params={"token": token, "timeout": timeout - 20, "memory": memory_mb},
                          json=payload, timeout=timeout)
    except requests.RequestException as e:
        raise SourceError(f"Apify 연결 실패: {e}") from e
    if r.status_code in (401, 403):
        raise SourceError("Apify 토큰이 올바르지 않거나 권한이 없어요")
    if r.status_code == 402:
        raise SourceError("Apify 사용량(크레딧)이 부족해요")
    if r.status_code >= 400:
        try:
            msg = r.json().get("error", {}).get("message", r.text[:200])
        except ValueError:
            msg = r.text[:200]
        raise SourceError(f"Apify HTTP {r.status_code}: {msg}")
    try:
        data = r.json()
    except ValueError:
        raise SourceError("Apify 응답을 읽을 수 없어요")
    if isinstance(data, dict):  # error object
        raise SourceError(f"Apify: {data.get('error', data)}")
    return data


def flights_payload(origin, dest, depart, ret="", adults=1, nonstop=False,
                    market="KR", currency="KRW", max_results=40):
    p = {
        "mode": "flights",
        "origin": origin,
        "destination": dest,
        "departDate": depart,
        "adults": int(adults),
        "cabinClass": "economy",
        "sortBy": "cheapest",
        "maxStops": "0" if nonstop else "any",
        "maxResultsPerSearch": int(max_results),
        "maxAgentsPerFlight": 6,
        "market": market,
        "currency": currency,
        "locale": "ko-KR",
    }
    if ret:
        p["returnDate"] = ret
    return p


TRUSTED_RATING = 4.3     # agents at or above this (with enough reviews) are preferred
LOW_RATING = 3.5         # agents below this get a warning
PREFER_WITHIN = 0.03     # pay up to 3% more to book with the airline or a well-rated agent


def pick_agent(agents: list[dict]) -> dict | None:
    """Cheapest seller, unless an airline-direct or well-rated seller is within 3% of it."""
    priced = [a for a in agents if a.get("price")]
    if not priced:
        return None
    cheapest = min(priced, key=lambda a: a["price"])

    def trusted(a):
        return a.get("isAirline") or ((a.get("rating") or 0) >= TRUSTED_RATING and (a.get("reviewCount") or 0) >= 50)
    if trusted(cheapest):
        return cheapest
    good = [a for a in priced if trusted(a) and a["price"] <= cheapest["price"] * (1 + PREFER_WITHIN)]
    return min(good, key=lambda a: a["price"]) if good else cheapest


def parse_flights(items, depart, ret) -> list[Offer]:
    out = []
    for it in items:
        if it.get("type") not in (None, "itinerary"):
            continue
        price = it.get("price")
        if price in (None, "", 0):
            continue
        agents = it.get("agents") or []
        cheapest = min((a for a in agents if a.get("price")), key=lambda a: a["price"], default=None)
        chosen = pick_agent(agents)
        if chosen and cheapest and chosen is not cheapest:
            price = chosen["price"]
        url = (chosen or {}).get("bookingUrl") or it.get("bookingUrl") or it.get("searchUrl", "")
        rating = (chosen or {}).get("rating") if chosen else it.get("cheapestAgentRating")
        airlines = it.get("airlines")
        if isinstance(airlines, list):
            airlines = ", ".join(str(a) for a in airlines)
        leg_airlines, legs = [], []
        for leg in it.get("legs") or []:
            cs = leg.get("carriers") or []
            name = ", ".join(c.get("name", "") for c in cs if c.get("name"))
            leg_airlines.append((cs[0] or {}).get("name", "") if cs else "")
            flights = []
            for seg in leg.get("segments") or []:
                num = str(seg.get("flightNumber") or "")
                mc = seg.get("marketingCarrier") or {}
                code = str(mc.get("code") or "")
                if code and num.startswith(code) and len(num) > len(code):
                    num = num[len(code):]          # Skyscanner prefixes its own carrier id
                num = num.lstrip("0") or num
                des = airline_iata(mc.get("name", "")) or (code if len(code) == 2 and code.isalnum() and not code.isdigit() else "")
                if num and des:
                    flights.append(f"{des} {num}")
            legs.append(make_leg(
                flight=", ".join(flights),
                airline=name,
                frm=(leg.get("origin") or {}).get("code", ""),
                to=(leg.get("destination") or {}).get("code", ""),
                dep=leg.get("departure", ""), arr=leg.get("arrival", ""),
                dur_min=leg.get("durationMinutes"), stops=leg.get("stopCount") or 0,
                via=[l.get("airport", "") for l in leg.get("layovers") or []],
            ))
        out.append(Offer(
            source="skyscanner",
            price=float(price),
            depart_date=it.get("departureDate") or depart,
            return_date=it.get("returnDate") or ret or "",
            airline=airlines or "",
            depart_time=it.get("departAt", "") or "",
            return_time=it.get("returnDepartAt", "") or "",
            stops=it.get("totalStops"),
            url=url,
            agent=(chosen or {}).get("name") or it.get("cheapestAgent") or "",
            extra={
                "agent_rating": rating,
                "agent_reviews": (chosen or {}).get("reviewCount"),
                "agent_is_airline": bool((chosen or {}).get("isAirline") or it.get("cheapestAgentIsAirline")),
                "agent_low": rating is not None and rating < LOW_RATING,
                "agent_stale": (chosen or {}).get("updateStatus") not in (None, "", "current"),
                "cheapest_price": (cheapest or {}).get("price"),
                "self_transfer": bool(it.get("isSelfTransfer")) and not it.get("isProtectedSelfTransfer"),
                "refundable": it.get("refundable"),
                "leg_airlines": leg_airlines,
                "legs": legs,
                "searchUrl": it.get("searchUrl", ""),
                "agents": [{"name": a.get("name"), "price": a.get("price"), "url": a.get("bookingUrl")}
                           for a in agents[:6]],
            },
        ))
    return out


def search(token, actor, origin, dest, depart, ret="", adults=1, nonstop=False,
           market="KR", currency="KRW", max_results=40):
    items = run_actor(token, actor, flights_payload(origin, dest, depart, ret, adults, nonstop,
                                                    market, currency, max_results))
    return parse_flights(items, depart, ret)


def calendar_payload(origin, dest, start, end, market="KR", currency="KRW",
                     monitor_name=None, reset=False):
    p = {
        "mode": "calendar",
        "origin": origin,
        "destination": dest,
        "departDate": start,
        "calendarEndDate": end,
        "market": market,
        "currency": currency,
        "locale": "ko-KR",
    }
    if monitor_name:
        # only changed rows are delivered (and billed) after the first run
        p.update({"monitorMode": True, "monitorName": monitor_name,
                  "monitorDeliver": "changes", "resetMonitor": bool(reset)})
    return p


def parse_calendar(items) -> list[dict]:
    rows = []
    for it in items:
        if it.get("type") not in (None, "price-day"):
            continue
        d, p = it.get("date"), it.get("price")
        if not d or p in (None, ""):
            continue
        rows.append({"date": str(d)[:10], "price": float(p), "url": it.get("searchUrl", ""),
                     "level": it.get("priceLevel")})
    return rows


def calendar(token, actor, origin, dest, start, end, market="KR", currency="KRW",
             monitor_name=None, reset=False):
    items = run_actor(token, actor, calendar_payload(origin, dest, start, end, market, currency,
                                                     monitor_name, reset))
    return parse_calendar(items)


def monthly_usage_usd(token) -> float:
    r = requests.get("https://api.apify.com/v2/users/me/usage/monthly", params={"token": token}, timeout=20)
    if r.status_code >= 400:
        raise SourceError(f"Apify 사용량 확인 실패 (HTTP {r.status_code})")
    d = r.json().get("data", {})
    return float(d.get("totalUsageCreditsUsdAfterVolumeDiscount") or d.get("totalUsageCreditsUsdBeforeVolumeDiscount") or 0)
