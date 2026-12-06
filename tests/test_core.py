import datetime as dt
import time

import pytest

from farehunt import detector, notify
from farehunt.config import Settings, new_watch
from farehunt.db import DB
from farehunt.engine import Engine
from farehunt.sources import google, naver, sales, skyscanner
from farehunt.sources.base import Offer, passes_time_filter

DAY = 86400


# ---------------------------------------------------------------- detector
def hist(prices, start_days_ago=20):
    now = time.time()
    return [{"price": p, "ts": now - (start_days_ago - i) * DAY} for i, p in enumerate(prices)]


def test_no_tier_without_history():
    v = detector.evaluate(100000, [], None, 15, 30)
    assert v.tier is None


def test_deal_and_mega():
    h = hist([200000] * 10)
    assert detector.evaluate(165000, h, 190000, 15, 30).tier == "deal"
    v = detector.evaluate(130000, h, 190000, 15, 30)
    assert v.tier == "mega" and v.all_time_low
    # big drop but not a new all-time low -> only deal
    assert detector.evaluate(130000, h, 120000, 15, 30).tier == "deal"


def test_target_and_google_insights():
    assert detector.evaluate(99000, [], None, 15, 30, target=100000).tier == "mega"
    ins = {"price_level": "low", "typical_price_range": [150000, 250000]}
    assert detector.evaluate(140000, [], None, 15, 30, insights=ins).tier == "deal"
    assert detector.evaluate(120000, [], None, 15, 30, insights=ins).tier == "mega"


def test_window_baseline_used_when_no_history():
    assert detector.evaluate(120000, [], None, 15, 30, window_baseline=200000).tier == "mega"


def test_should_alert_dedup():
    now = time.time()
    last = {"tier": "deal", "price": 150000, "ts": now - 3600}
    assert not detector.should_alert(last, "deal", 149000, now=now)
    assert detector.should_alert(last, "deal", 140000, now=now)
    assert detector.should_alert(last, "mega", 150000, now=now)
    assert detector.should_alert(None, "deal", 1, now=now)


# ---------------------------------------------------------------- sources
def test_google_parse_and_params():
    p = google.build_params("k", "OSA", "SEL", "2027-02-07", "2027-02-11", return_after=17)
    assert p["departure_id"] == "KIX,ITM" and p["arrival_id"] == "ICN,GMP"
    assert p["type"] == 1 and p["return_times"] == "17,23"
    data = {
        "search_metadata": {"google_flights_url": "https://g/x"},
        "best_flights": [{"price": 180000, "flights": [
            {"airline": "Peach", "departure_airport": {"time": "2027-02-07 09:10"}}]}],
        "other_flights": [{"price": 150000, "flights": [
            {"airline": "Jeju Air", "departure_airport": {"time": "2027-02-07 13:00"}},
            {"airline": "Jeju Air", "departure_airport": {"time": "2027-02-07 16:00"}}]}],
        "price_insights": {"lowest_price": 150000, "price_level": "low", "typical_price_range": [160000, 260000]},
    }
    offers, ins = google.parse(data, "2027-02-07", "2027-02-11")
    assert min(o.price for o in offers) == 150000
    assert offers[1].stops == 1 and offers[0].url == "https://g/x"
    assert ins["price_level"] == "low"
    assert google.parse({"error": "Google Flights hasn't returned any results for this query."}, "a", "b") == ([], {})


def test_skyscanner_parse():
    items = [{"type": "itinerary", "price": 170000, "departAt": "2027-02-07T09:00:00",
              "returnDepartAt": "2027-02-11T19:30:00", "cheapestAgent": "Trip.com", "totalStops": 0,
              "airlines": ["Peach"], "bookingUrl": "https://sky/book",
              "agents": [{"name": "Trip.com", "price": 170000, "bookingUrl": "https://sky/trip"}]},
             {"type": "summary"}]
    offers = skyscanner.parse_flights(items, "2027-02-07", "2027-02-11")
    assert len(offers) == 1 and offers[0].agent == "Trip.com" and offers[0].airline == "Peach"
    assert passes_time_filter(offers[0], None, 17)
    assert not passes_time_filter(offers[0], None, 20)
    cal = skyscanner.parse_calendar([{"type": "price-day", "date": "2027-02-07", "price": 60000, "searchUrl": "u"}])
    assert cal == [{"date": "2027-02-07", "price": 60000.0, "url": "u", "level": None}]
    p = skyscanner.calendar_payload("OSA", "SEL", "2027-01-01", "2027-03-01", monitor_name="m", reset=True)
    assert p["monitorMode"] and p["resetMonitor"] and p["mode"] == "calendar"


def test_naver_helpers():
    assert naver.build_url("OSA", "SEL", "2027-02-07", "2027-02-11") == \
        "https://flight.naver.com/flights/international/OSA-SEL-20270207/SEL-OSA-20270211?adult=1&fareType=Y"
    assert "domestic" in naver.build_url("GMP", "CJU", "2027-02-07")
    assert naver.extract_min_price(["왕복 152,300원~", "필터 3,000원", "189,000 원"]) == 152300


def test_sales_lines():
    html = "<html><script>var x='특가'</script><div>겨울 특가 세일 오픈!</div><p>공지사항</p><li>SALE 2/1~2/7</li></html>"
    lines = sales.sale_lines(sales.page_lines(html), ["특가", "SALE"])
    assert lines == ["겨울 특가 세일 오픈!", "SALE 2/1~2/7"]


# ---------------------------------------------------------------- engine
class FakeSources:
    def __init__(self):
        self.g_price = 200000
        self.s_price = 210000
        self.cal_out = {}
        self.cal_back = {}
        self.sale = ["기존 공지 특가"]
        self.calls = []

    def google(self, w, dep, ret):
        self.calls.append(("google", dep, ret))
        return [Offer("google", self.g_price, dep, ret, url="https://g")], {}

    def skyscanner(self, w, dep, ret, max_results=40):
        self.calls.append(("sky", dep, ret))
        return [Offer("skyscanner", self.s_price, dep, ret, url="https://s", agent="Trip.com",
                      depart_time=f"{dep}T10:00:00", return_time=f"{ret}T18:00:00")]

    def calendar(self, w, origin, dest, start, end, monitor_name, reset):
        rows = self.cal_out if monitor_name.endswith("out") else self.cal_back
        return [{"date": d, "price": p, "url": f"https://cal/{d}"} for d, p in rows.items()]

    def naver(self, w, dep, ret):
        return []

    def sale_lines(self, url, kws):
        return list(self.sale)


@pytest.fixture
def env(tmp_path, monkeypatch):
    sent = []
    opened = []
    monkeypatch.setattr(notify, "telegram_send", lambda *a, **k: sent.append(a))
    monkeypatch.setattr(notify, "toast", lambda *a, **k: None)
    monkeypatch.setattr(notify, "open_url", lambda u: opened.append(u))
    s = Settings(tmp_path / "s.json")
    s.set("telegram_token", "t")
    s.set("telegram_chat_id", "c")
    db = DB(tmp_path / "h.db")
    fake = FakeSources()
    return s, db, fake, Engine(s, db, fake), sent, opened


def seed_history(db, wid, key, price, days=10):
    now = time.time()
    for i in range(days):
        db.add_obs(wid, key, "best", price, ts=now - (days - i) * DAY)


def test_fixed_mode_alerts_once(env):
    s, db, fake, eng, sent, opened = env
    dep = (dt.date.today() + dt.timedelta(days=30)).isoformat()
    ret = (dt.date.today() + dt.timedelta(days=34)).isoformat()
    w = new_watch(name="t", mode="fixed", date_pairs=[[dep, ret]], return_after_hour=17)
    key = f"{dep}|{ret}"
    seed_history(db, w["id"], key, 200000)
    fake.g_price, fake.s_price = 205000, 120000       # skyscanner way cheaper -> mega
    msg = eng.check_watch(w)
    assert "역대급" in msg and len(sent) == 1 and opened == ["https://s"]
    eng.check_watch(w)                                   # same price -> no duplicate alert
    assert len(sent) == 1
    fake.s_price = 100000                                # cheaper again -> alert
    eng.check_watch(w)
    assert len(sent) == 2


def test_fixed_mode_time_filter(env):
    s, db, fake, eng, sent, opened = env
    dep = (dt.date.today() + dt.timedelta(days=30)).isoformat()
    ret = (dt.date.today() + dt.timedelta(days=34)).isoformat()
    w = new_watch(mode="fixed", date_pairs=[[dep, ret]], return_after_hour=19,
                  sources={"google": False, "skyscanner": True, "naver": False})
    msg = eng.check_watch(w)                             # sky offer returns 18:00 -> filtered out
    assert "결과 없음" in msg


def test_flex_mode(env):
    s, db, fake, eng, sent, opened = env
    t = dt.date.today()
    for i in range(1, 40):
        d = (t + dt.timedelta(days=i)).isoformat()
        fake.cal_out[d] = 90000
        fake.cal_back[d] = 90000
    cheap = (t + dt.timedelta(days=20)).isoformat()
    fake.cal_out[cheap] = 30000                          # one crazy-cheap outbound day
    fake.s_price = 125000                                # confirmed round trip
    w = new_watch(mode="flex", flex_days_ahead=30, flex_trip_min=3, flex_trip_max=5,
                  deal_pct=20, mega_pct=30, sources={"google": False, "skyscanner": True, "naver": False})
    msg = eng.check_watch(w)
    assert cheap in msg and "역대급" in msg
    assert len(sent) == 1 and opened == ["https://s"]
    assert ("sky", cheap, (t + dt.timedelta(days=23)).isoformat()) in fake.calls


def test_flex_mode_quiet_when_normal(env):
    s, db, fake, eng, sent, opened = env
    t = dt.date.today()
    for i in range(1, 40):
        d = (t + dt.timedelta(days=i)).isoformat()
        fake.cal_out[d] = 90000 + (i % 5) * 3000
        fake.cal_back[d] = 90000 + (i % 3) * 3000
    w = new_watch(mode="flex", flex_days_ahead=30, sources={"google": False, "skyscanner": True, "naver": False})
    eng.check_watch(w)
    assert sent == []


def test_sales(env):
    s, db, fake, eng, sent, opened = env
    eng.check_sales()                                    # first run seeds silently
    assert sent == []
    fake.sale = ["기존 공지 특가", "피치 48시간 SALE 오픈 특가"]
    msg = eng.check_sales()
    assert "2건" in msg and len(sent) == 2               # one new line on each of the 2 default pages
    eng.check_sales()
    assert len(sent) == 2                                # nothing new -> silent
