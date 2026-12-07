"""Google Flights via SerpApi (https://serpapi.com/google-flights-api)."""
from __future__ import annotations

import requests

from ..config import airports_for
from .base import Offer, SourceError, make_leg
from ..airlines import parse_legroom

ENDPOINT = "https://serpapi.com/search.json"


def build_params(api_key, origin, dest, depart, ret, adults=1, nonstop=False,
                 outbound_hours=None, return_hours=None, currency="KRW", gl="kr", hl="ko"):
    p = {
        "engine": "google_flights",
        "api_key": api_key,
        "departure_id": airports_for(origin),
        "arrival_id": airports_for(dest),
        "outbound_date": depart,
        "type": 1 if ret else 2,
        "currency": currency,
        "hl": hl,
        "gl": gl,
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
                       "legs": [leg], "departure_token": it.get("departure_token"),
                       "booking_token": it.get("booking_token")},
            ))
    insights = data.get("price_insights") or {}
    return offers, insights


def search(api_key, origin, dest, depart, ret="", adults=1, nonstop=False,
           outbound_hours=None, return_hours=None, currency="KRW", timeout=60, gl="kr", hl="ko"):
    if not api_key:
        raise SourceError("SerpApi 키가 설정되지 않았어요")
    params = build_params(api_key, origin, dest, depart, ret, adults, nonstop,
                          outbound_hours, return_hours, currency, gl, hl)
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
    leg = dict(best.extra["legs"][0])
    if best.extra.get("booking_token"):
        leg["_booking_token"] = best.extra["booking_token"]
    return leg


def booking_options(api_key, origin, dest, depart, ret, booking_token, adults=1, currency="KRW",
                    timeout=20) -> list[dict]:
    """Every seller of one chosen itinerary (airline site and travel agencies), cheapest first.
    [{"name", "price", "airline", "url", "post"}]"""
    params = build_params(api_key, origin, dest, depart, ret, adults, currency=currency)
    params["booking_token"] = booking_token
    for k in ("sort_by", "stops"):
        params.pop(k, None)
    try:
        data = requests.get(ENDPOINT, params=params, timeout=timeout).json()
    except Exception as e:
        raise SourceError(f"SerpApi 예약 링크 조회 실패: {e}") from e
    if data.get("error"):
        raise SourceError(f"SerpApi: {data['error']}")
    out = []
    for o in data.get("booking_options") or []:
        t = o.get("together")
        if not t:                       # sold as two separate tickets: not comparable as one price
            continue
        br = t.get("booking_request") or {}
        out.append({"name": t.get("book_with", ""), "price": float(t.get("price") or 0) or None,
                    "airline": bool(t.get("airline")), "url": br.get("url", ""), "post": br.get("post_data") or ""})
    out.sort(key=lambda x: (x["price"] is None, x["price"] or 0))
    return out


def booking_page(api_key, origin, dest, depart, ret, booking_token, adults=1, currency="KRW",
                 timeout=20, options: list[dict] | None = None) -> dict | None:
    """The page to open for a 역대급 deal: the airline's own checkout when it sells this itinerary,
    otherwise the cheapest seller. Opening it lands on the booking page with the flights selected."""
    opts = options if options is not None else booking_options(api_key, origin, dest, depart, ret,
                                                                booking_token, adults, currency, timeout)
    opts = [o for o in opts if o.get("url")]
    if not opts:
        return None
    air = [o for o in opts if o["airline"]]
    cheapest = opts[0]
    pick = air[0] if air and (not cheapest["price"] or not air[0]["price"]
                              or air[0]["price"] <= cheapest["price"] * 1.02) else cheapest
    return {"name": pick["name"], "url": pick["url"], "post": pick["post"]}


def booking_launcher(page: dict, folder: str) -> str:
    """A tiny local page that POSTs to Google's booking redirect, landing on the seller's checkout.
    Returns its file:// URL."""
    import html as _h
    import os
    from urllib.parse import parse_qsl
    fields = "".join(f'<input type="hidden" name="{_h.escape(k)}" value="{_h.escape(v)}">'
                     for k, v in parse_qsl(page.get("post") or "", keep_blank_values=True))
    method = "post" if page.get("post") else "get"
    doc = (f'<!doctype html><meta charset="utf-8"><title>FAREHUNT · 예약 페이지로 이동 중</title>'
           f'<body style="background:#0f1115;color:#ddd;font-family:sans-serif;padding:40px">'
           f'{_h.escape(page.get("name") or "")} 예약 페이지로 이동 중...'
           f'<form id="f" method="{method}" action="{_h.escape(page["url"])}">{fields}</form>'
           f'<script>document.getElementById("f").submit()</script>')
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, "farehunt_booking.html")
    with open(path, "w", encoding="utf-8") as f:
        f.write(doc)
    return "file:///" + path.replace("\\", "/").lstrip("/")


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
