"""Naver Flights (flight.naver.com) via a hidden browser window.

Naver has no public API, so this opens the normal results page in headless Microsoft Edge
(falls back to Chrome) and reads the itinerary cards from the rendered page text.
Covers Korean OTAs (인터파크, 마이리얼트립, 하나투어 ...). Only "모든 결제수단" prices are used,
card-only discounted prices are ignored.
"""
from __future__ import annotations

import re
import subprocess
import sys
import atexit
import threading
import time

from .base import Offer, SourceError, UA, make_leg

KOREAN_AIRPORTS = {"SEL", "ICN", "GMP", "PUS", "CJU", "TAE", "CJJ", "KWJ", "RSU", "USN", "MWX", "YNY", "KUV", "WJU", "HIN", "KPO"}
TIME_AP = re.compile(r"^(\d{2}):(\d{2})([A-Z]{3})$")
PRICE = re.compile(r"^[\d,]{4,}$")
ALL_PAYMENT = "모든 결제수단"


def build_url(origin, dest, depart, ret="", adults=1):
    o, d = origin.upper(), dest.upper()
    kind = "domestic" if o in KOREAN_AIRPORTS and d in KOREAN_AIRPORTS else "international"
    seg = f"{o}-{d}-{depart.replace('-', '')}"
    if ret:
        seg += f"/{d}-{o}-{ret.replace('-', '')}"
    return f"https://flight.naver.com/flights/{kind}/{seg}?adult={int(adults)}&fareType=Y"


def _leg(dep_line, arr_line, dur_line, date):
    a, b = TIME_AP.match(dep_line), TIME_AP.match(arr_line)
    if not a or not b:
        return None
    stops = 0 if "직항" in dur_line else (int(m.group(1)) if (m := re.search(r"(\d+)회", dur_line)) else 1)
    h = re.search(r"(\d+)시간", dur_line)
    mi = re.search(r"(\d+)분", dur_line)
    dur = (int(h.group(1)) * 60 if h else 0) + (int(mi.group(1)) if mi else 0) or None
    dep_t = f"{date} {a.group(1)}:{a.group(2)}"
    # arrival date: same day unless the clock goes backwards (overnight)
    arr_date = date
    if (int(b.group(1)), int(b.group(2))) < (int(a.group(1)), int(a.group(2))):
        import datetime as _dt
        arr_date = (_dt.date.fromisoformat(date) + _dt.timedelta(days=1)).isoformat()
    return {"time": dep_t, "arr": f"{arr_date} {b.group(1)}:{b.group(2)}", "from": a.group(3),
            "to": b.group(3), "stops": stops, "dur_min": dur}


BADGE = re.compile(r"^(CO2|최저가|추천|특가|인기|단독|\+\d|좌석|잔여|마감)")
BOUNDARY = ("원~", "로그인 후 특가확인")


def parse_cards(text: str, depart: str, ret: str = "", url: str = "") -> list[Offer]:
    """Parse rendered result text into offers.

    A card is the run of lines between the previous card's "원~"/"로그인 후 특가확인" and
    "성인/... / 왕복 / 274,070 / 원~". Inside: airline name lines, then per leg
    "07:40KIX" "09:45ICN" "직항, 02시간 05분" (mixed-airline cards repeat the airline before the return leg).
    """
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    trip_word = "왕복" if ret else "편도"
    n_legs = 2 if ret else 1
    seen, out = set(), []
    for i, ln in enumerate(lines):
        if ln != trip_word or i + 2 >= len(lines) or not PRICE.match(lines[i + 1]) or not lines[i + 2].startswith("원"):
            continue
        pay = lines[i - 1] if i else ""
        if not pay.startswith("성인") or ALL_PAYMENT not in pay:
            continue
        j = i - 2
        while j >= 0 and lines[j] not in BOUNDARY and i - j < 40:
            j -= 1
        card = lines[j + 1:i - 1]
        legs, k = [], 0
        while k < len(card):
            c = card[k]
            if TIME_AP.match(c) and k + 2 < len(card) and TIME_AP.match(card[k + 1]):
                leg = _leg(c, card[k + 1], card[k + 2], depart if not legs else ret)
                if leg:
                    b = k - 1
                    while b >= 0 and (BADGE.match(card[b]) or TIME_AP.match(card[b])):
                        b -= 1
                    prev = card[b] if b >= 0 else ""
                    leg["airline"] = prev if prev and "시간" not in prev and len(prev) <= 30 else ""
                    legs.append(leg)
                k += 3
                continue
            k += 1
        if len(legs) != n_legs:
            continue
        for a, b in zip(legs, legs[1:]):
            b["airline"] = b["airline"] or a["airline"]
        names = []
        for leg in legs:
            if leg["airline"] and leg["airline"] not in names:
                names.append(leg["airline"])
        price = float(lines[i + 1].replace(",", ""))
        key = (tuple(l["time"] for l in legs), price, tuple(names))
        if key in seen:
            continue
        seen.add(key)
        out.append(Offer(
            source="naver", price=price, depart_date=depart, return_date=ret or "",
            airline=", ".join(names), depart_time=legs[0]["time"],
            return_time=legs[1]["time"] if ret else "",
            stops=sum(l["stops"] for l in legs), url=url, agent="네이버 항공권",
            extra={"legs": [make_leg(airline=l["airline"], frm=l["from"], to=l["to"], dep=l["time"],
                                     arr=l["arr"], dur_min=l["dur_min"], stops=l["stops"]) for l in legs],
                   "leg_airlines": [l["airline"] for l in legs]},
        ))
    return out


def _driver():
    try:
        from selenium import webdriver
    except ImportError as e:
        raise SourceError("selenium이 설치되어 있지 않아요") from e
    errors = []
    for kind in ("edge", "chrome"):
        try:
            if kind == "edge":
                from selenium.webdriver.edge.options import Options
                from selenium.webdriver.edge.service import Service
            else:
                from selenium.webdriver.chrome.options import Options
                from selenium.webdriver.chrome.service import Service
            o = Options()
            for a in ("--headless=new", "--window-size=1400,1000", "--disable-gpu", "--lang=ko-KR",
                      "--no-sandbox", f"--user-agent={UA}"):
                o.add_argument(a)
            svc = Service()
            if sys.platform == "win32":   # no console window flashing up for the driver process
                svc.creation_flags = subprocess.CREATE_NO_WINDOW
            return webdriver.Edge(options=o, service=svc) if kind == "edge" else webdriver.Chrome(options=o, service=svc)
        except Exception as e:
            errors.append(f"{kind}: {str(e).splitlines()[0][:120]}")
    raise SourceError("브라우저 실행 실패 (" + " / ".join(errors) + ")")


# One headless browser is kept open and reused between searches: starting Edge takes
# 5-15 s and most of a run's Naver searches come back to back. It is closed after a few idle
# minutes, recycled every MAX_USES searches, and replaced whenever it stops responding.
_LOCK = threading.RLock()
_POOL = {"driver": None, "uses": 0, "last": 0.0, "reaper": None}
MAX_USES = 30
IDLE_CLOSE = 300


def close_browser():
    with _LOCK:
        d, _POOL["driver"] = _POOL["driver"], None
        if d is not None:
            try:
                d.quit()
            except Exception:  # noqa: BLE001
                pass


def _reaper():
    while True:
        time.sleep(30)
        with _LOCK:
            if _POOL["driver"] is not None and time.time() - _POOL["last"] > IDLE_CLOSE:
                close_browser()


def _get_driver():
    d = _POOL["driver"]
    if d is not None:
        try:
            _ = d.current_url              # still alive?
        except Exception:  # noqa: BLE001
            close_browser()
            d = None
    if d is not None and _POOL["uses"] >= MAX_USES:
        close_browser()
        d = None
    if d is None:
        d = _POOL["driver"] = _driver()
        _POOL["uses"] = 0
        _POOL["last"] = time.time()
        if _POOL["reaper"] is None:
            _POOL["reaper"] = threading.Thread(target=_reaper, daemon=True)
            _POOL["reaper"].start()
    _POOL["uses"] += 1
    return d


atexit.register(close_browser)


def search(origin, dest, depart, ret="", adults=1, wait=60):
    """Prices are per person (Naver shows the adult fare even for several adults)."""
    with _LOCK:
        try:
            return _search(origin, dest, depart, ret, adults, wait)
        except SourceError:
            raise
        except Exception:  # broken browser session: start a fresh one and try once more
            close_browser()
            return _search(origin, dest, depart, ret, adults, wait)
        finally:
            _POOL["last"] = time.time()


def _forget(driver):
    """Drop cookies and site storage (local/session storage, IndexedDB, service workers) so no search
    is influenced by the ones before it. The browser profile is already a throwaway temp profile,
    never the user's own Edge/Chrome; the HTTP cache is kept because it only holds page scripts."""
    try:
        driver.execute_cdp_cmd("Network.clearBrowserCookies", {})
        for origin in ("https://flight.naver.com", "https://m-flight.naver.com", "https://www.naver.com"):
            driver.execute_cdp_cmd("Storage.clearDataForOrigin",
                                   {"origin": origin, "storageTypes": "cookies,local_storage,session_storage,"
                                    "indexeddb,websql,service_workers,cache_storage"})
    except Exception:  # noqa: BLE001
        try:
            driver.delete_all_cookies()
        except Exception:  # noqa: BLE001
            pass


def _search(origin, dest, depart, ret, adults, wait):
    from selenium.webdriver.common.by import By

    url = build_url(origin, dest, depart, ret, adults)
    driver = _get_driver()
    if True:
        driver.get("about:blank")           # never read the previous search's page
        _forget(driver)                     # every search starts as a brand-new visitor
        driver.get(url)
        # Cheap stability check: watch the page text length inside the browser (an int, not the whole
        # page) and only pull and parse the full text once it has stopped changing.
        offers, text = [], ""
        deadline = time.time() + wait
        last_len, stable = -1, 0
        while time.time() < deadline:
            time.sleep(1.0)
            try:
                n = driver.execute_script("return document.body ? document.body.innerText.length : 0")
            except Exception:  # noqa: BLE001
                n = -1
            if n == last_len and n > 2000:
                stable += 1
            else:
                stable = 0
            last_len = n
            if stable >= 3:
                text = driver.find_element(By.TAG_NAME, "body").text
                offers = parse_cards(text, depart, ret, url)
                if offers:
                    break
                stable = 0
        if not offers:
            text = driver.find_element(By.TAG_NAME, "body").text
            offers = parse_cards(text, depart, ret, url)
        if not offers:
            if "자동입력" in text or "captcha" in text.lower():
                raise SourceError("네이버 봇 확인 화면이 떠서 건너뛰었어요")
            if "검색 결과가 없" in text:
                return []
            raise SourceError("네이버 결과에서 가격을 찾지 못했어요 (화면 구조 변경 가능)")
        return offers
