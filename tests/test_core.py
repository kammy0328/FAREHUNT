import datetime as dt
import json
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
    p = google.build_params("k", "OSA", "SEL", "2027-02-07", "2027-02-11",
                            outbound_hours=[9, 16], return_hours=[17, 23])
    assert p["departure_id"] == "KIX,ITM" and p["arrival_id"] == "ICN,GMP"
    assert p["type"] == 1 and p["outbound_times"] == "9,16" and p["return_times"] == "17,23"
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
    assert passes_time_filter(offers[0], None, [17, 23])
    assert not passes_time_filter(offers[0], None, [20, 23])
    assert not passes_time_filter(offers[0], [10, 16], None)   # departs 09:00
    cal = skyscanner.parse_calendar([{"type": "price-day", "date": "2027-02-07", "price": 60000, "searchUrl": "u"}])
    assert cal == [{"date": "2027-02-07", "price": 60000.0, "url": "u", "level": None}]
    p = skyscanner.calendar_payload("OSA", "SEL", "2027-01-01", "2027-03-01", monitor_name="m", reset=True)
    assert p["monitorMode"] and p["resetMonitor"] and p["mode"] == "calendar"


def test_naver_helpers():
    assert naver.build_url("OSA", "SEL", "2027-02-07", "2027-02-11") == \
        "https://flight.naver.com/flights/international/OSA-SEL-20270207/SEL-OSA-20270211?adult=1&fareType=Y"
    assert "domestic" in naver.build_url("GMP", "CJU", "2027-02-07")
    import pathlib
    text = (pathlib.Path(__file__).parent / "naver_sample.txt").read_text(encoding="utf-8")
    offers = naver.parse_cards(text, "2027-02-07", "2027-02-11", "u")
    assert len(offers) > 50
    cheapest = min(offers, key=lambda o: o.price)
    assert cheapest.price == 274070 and cheapest.airline == "피치항공"
    assert cheapest.depart_time == "2027-02-07 07:40" and cheapest.return_time == "2027-02-11 21:00"
    mixed = [o for o in offers if "," in o.airline]
    assert mixed and all(len(o.extra["leg_airlines"]) == 2 for o in mixed)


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

    def serp_left(self):
        return 200

    def apify_usage(self):
        return 1.2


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
    w = new_watch(name="t", mode="fixed", date_pairs=[[dep, ret]], return_hours=[17, 23], include_bag=False)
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
    w = new_watch(mode="fixed", date_pairs=[[dep, ret]], return_hours=[19, 23],
                  sources={"google": False, "skyscanner": True, "naver": False})
    msg = eng.check_watch(w)                             # sky offer returns 18:00 -> filtered out
    assert "항공편 없음" in msg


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
    w = new_watch(mode="flex", flex_days_ahead=30, flex_trip_min=3, flex_trip_max=5, include_bag=False,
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
    assert "1건" in msg and len(sent) == 1               # one new line on the enabled default page
    eng.check_sales()
    assert len(sent) == 1                                # nothing new -> silent


def test_baggage_fees():
    from farehunt import baggage
    t = baggage.DEFAULT_BAG_FEES
    assert baggage.fee_for("피치항공", t) == (40000, True)
    assert baggage.fee_for("대한항공", t) == (0, True)
    assert baggage.fee_for("티웨이항공", t)[0] == 40000
    assert baggage.fee_for("Asiana Airlines", t) == (0, True)
    assert baggage.fee_for("모르는항공", t) == (baggage.UNKNOWN_FEE, False)
    # mixed itinerary: Korean Air out, Jeju Air back
    assert baggage.bag_total(["대한항공", "제주항공"], "", 2, 1, t) == (40000, True)
    # only outbound airline known -> assume same airline back
    assert baggage.bag_total([], "피치항공", 2, 2, t) == (160000, True)
    txt = baggage.table_to_text(t)
    assert baggage.text_to_table(txt, t)[0]["aliases"] == t[0]["aliases"]
    with pytest.raises(ValueError):
        baggage.text_to_table("피치항공 = 사만원", t)


def test_bag_changes_winner(env):
    s, db, fake, eng, sent, opened = env
    dep = (dt.date.today() + dt.timedelta(days=30)).isoformat()
    ret = (dt.date.today() + dt.timedelta(days=34)).isoformat()
    w = new_watch(mode="fixed", date_pairs=[[dep, ret]], include_bag=True)
    fake.google = lambda w, d, r: ([Offer("google", 300000, d, r, airline="대한항공", url="g")], {})
    fake.skyscanner = lambda w, d, r: [Offer("skyscanner", 270000, d, r, airline="피치항공", url="s",
                                             extra={"leg_airlines": ["피치항공", "피치항공"]})]
    msg = eng.check_watch(w)
    # Peach is cheaper on fare, but +40,000 x 2 legs of bags makes Korean Air (bag included) the winner
    assert "300,000원 (구글)" in msg
    rows = db.latest(w["id"], 10)
    best = [r for r in rows if r["source"] == "best"][0]
    sky = [r for r in rows if r["source"] == "skyscanner"][0]
    assert best["key"].endswith("|bag") and best["price"] == 300000 and sky["price"] == 350000


def test_time_range_overnight():
    from farehunt.sources.base import in_range
    assert in_range(23, [22, 2]) and in_range(1, [22, 2]) and not in_range(12, [22, 2])
    assert in_range(None, [9, 16]) and in_range(5, None)


def test_fault_alert_after_three_failures(env):
    from farehunt.sources.base import SourceError
    s, db, fake, eng, sent, opened = env
    dep = (dt.date.today() + dt.timedelta(days=30)).isoformat()
    w = new_watch(name="고장", mode="fixed", date_pairs=[[dep, ""]],
                  sources={"google": True, "skyscanner": False, "naver": False})

    def boom(*a, **k):
        raise SourceError("SerpApi: Invalid API key")
    fake.google = boom
    for _ in range(2):
        eng.check_watch(w)
    assert not any("문제 알림" in m[2] for m in sent)
    eng.check_watch(w)
    faults = [m for m in sent if "문제 알림" in m[2]]
    assert len(faults) == 1 and "3회 연속" in faults[0][2]
    for _ in range(3):
        eng.check_watch(w)
    assert len([m for m in sent if "문제 알림" in m[2]]) == 1   # not repeated within a day


def test_daily_summary(env, monkeypatch):
    s, db, fake, eng, sent, opened = env
    photos = []
    monkeypatch.setattr(notify, "telegram_photo", lambda *a, **k: photos.append(a))
    w = s.watches()[1]
    now = time.time()
    key = f"{w['date_pairs'][0][0]}|{w['date_pairs'][0][1]}|bag"
    for i, p in enumerate([330000, 320000, 310000]):
        db.add_obs(w["id"], key, "best", p, w["date_pairs"][0][0], w["date_pairs"][0][1], "u", ts=now - (2 - i) * 86400)
    text = eng.daily_summary()
    assert "아침 요약" in text and "310,000원" in text and "▼10,000" in text and "30일 최저 갱신" in text
    assert "구글 남은 검색 200회" in text and "$1.20" in text
    assert len(photos) == 1


def test_summary_due(tmp_path):
    from farehunt.scheduler import Scheduler, SUMMARY_ID
    s = Settings(tmp_path / "s.json")
    db = DB(tmp_path / "h.db")
    sc = Scheduler(s, db, None)
    s.set("summary_hour", 9)
    t8 = time.mktime((2027, 1, 5, 8, 0, 0, 0, 0, -1))
    t10 = time.mktime((2027, 1, 5, 10, 0, 0, 0, 0, -1))
    assert not sc.summary_due(t8) and sc.summary_due(t10)
    db._exec("INSERT INTO runs(watch_id,ts,level,message) VALUES (?,?,?,?)", (SUMMARY_ID, t10, "ok", "x"))
    assert not sc.summary_due(t10 + 3600)


def test_chart_renders(tmp_path):
    from farehunt import chart
    t = dt.date.today()
    img = chart.render({"a": [(t - dt.timedelta(days=2), 300000), (t, 280000)]}, "제목", "부제")
    assert img.size == (1920, 880)
    assert chart.render({}, "빈 그래프").size == (1920, 880)


def test_settings_migration(tmp_path):
    import json
    p = tmp_path / "s.json"
    old = {k: v for k, v in new_watch().items() if k not in ("outbound_hours", "return_hours")}
    p.write_text(json.dumps({"watches": [dict(old, outbound_after_hour=9, return_after_hour=17)]}))
    w = Settings(p).watches()[0]
    assert w["outbound_hours"] == [9, 23] and w["return_hours"] == [17, 23]
    assert "return_after_hour" not in w


def test_alert_shows_leg_times(env):
    from farehunt.sources.base import make_leg
    s, db, fake, eng, sent, opened = env
    dep = (dt.date.today() + dt.timedelta(days=30)).isoformat()
    ret = (dt.date.today() + dt.timedelta(days=34)).isoformat()
    w = new_watch(name="시간표시", mode="fixed", date_pairs=[[dep, ret]], include_bag=True, target_price=400000,
                  sources={"google": True, "skyscanner": False, "naver": False})
    out = make_leg("피치항공", "MM 737", "KIX", "GMP", f"{dep} 10:20", f"{dep} 12:20", 120, 0)
    back = make_leg("제주항공", "7C 1302", "ICN", "KIX", f"{ret} 23:30", f"{ret} 01:15", 105, 0)
    back["arr"] = (dt.date.fromisoformat(ret) + dt.timedelta(days=1)).isoformat() + " 01:15"
    fake.google = lambda w, d, r: ([Offer("google", 250000, d, r, airline="피치항공", url="g",
                                         extra={"legs": [out], "departure_token": "T",
                                                "leg_airlines": ["피치항공", "피치항공"]})], {})
    fake.google_return = lambda w, o: back
    eng.check_watch(w)
    msg = sent[-1][2]
    assert "가는 편</b> · <b>MM 737</b> 피치항공" in msg and "<b>10:20</b> KIX → <b>12:20</b> GMP" in msg
    assert "직항 · 2시간 · 좌석 간격 좁음 (28~29인치, 항공사 기준)" in msg
    assert "오는 편</b> · <b>7C 1302</b> 제주항공" in msg and "<b>23:30</b> ICN → <b>01:15</b>(+1) KIX" in msg
    assert "330,000원" in msg   # 250,000 + Peach 40,000 + Jeju 40,000 after the real return airline is known
    assert "수하물 <b>추가해서 계산</b>" in msg


def test_flex_watch_is_seoul_to_osaka(tmp_path):
    import json
    from farehunt.config import default_watches
    flex = default_watches()[0]
    assert (flex["origin"], flex["destination"], flex["mode"]) == ("SEL", "OSA", "flex")
    old = dict(new_watch(), name="오사카↔서울 상시 (역대급 특가)", mode="flex", origin="OSA", destination="SEL", id="old1")
    p = tmp_path / "s.json"
    p.write_text(json.dumps({"watches": [old]}))
    w = Settings(p).watches()[0]
    assert (w["origin"], w["destination"]) == ("SEL", "OSA") and w["id"] != "old1" and w["name"].startswith("서울→오사카")
    assert Settings(p).watches()[0]["id"] == w["id"]   # migrates only once


def test_backup_before_upgrade(tmp_path, monkeypatch):
    from farehunt import config
    monkeypatch.setattr(config, "app_dir", lambda: tmp_path)
    monkeypatch.setattr(config, "SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "history.db")
    (tmp_path / "settings.json").write_text("{}")
    (tmp_path / "history.db").write_bytes(b"x")
    (tmp_path / "last_version.txt").write_text("1.1.1")
    dest = config.backup_before_upgrade()
    assert dest and (dest / "history.db").read_bytes() == b"x" and dest.name.startswith("1.1.1_")
    assert config.backup_before_upgrade() is None          # same version -> no second backup
    assert (tmp_path / "history.db").exists()               # originals untouched


def test_links_round_trip():
    from farehunt import links
    u = links.skyscanner("SEL", "OSA", "2027-01-14", "2027-01-18")
    assert u.startswith("https://www.skyscanner.co.kr/transport/flights/sela/osaa/270114/270118/") and "rtn=1" in u
    assert "/icn/kix/" in links.skyscanner("ICN", "KIX", "2027-01-14", "2027-01-18")
    assert "SEL-OSA-20270114/OSA-SEL-20270118" in links.naver_url("SEL", "OSA", "2027-01-14", "2027-01-18")


def test_flex_quiet_run_checks_round_trip_with_naver_only(env):
    s, db, fake, eng, sent, opened = env
    t = dt.date.today()
    for i in range(1, 40):
        d = (t + dt.timedelta(days=i)).isoformat()
        fake.cal_out[d] = 90000 + (i % 5) * 3000
        fake.cal_back[d] = 90000 + (i % 3) * 3000
    calls = []
    fake.naver = lambda w, d, r: calls.append((d, r)) or [Offer("naver", 230000, d, r, airline="진에어", url="n")]
    w = new_watch(mode="flex", alt_airports=False, flex_days_ahead=30, include_bag=True, return_hours=[17, 23],
                  sources={"google": True, "skyscanner": True, "naver": True})
    msg = eng.check_watch(w)
    assert len(calls) == 3 and not any(c[0] == "sky" for c in fake.calls)   # no paid (Apify) searches
    assert calls[1][1] == "" and calls[2][1] == ""          # + one-way out and one-way back (conditioned combo)
    assert [c for c in fake.calls if c[0] == "google"] and all(c[2] == "" for c in fake.calls if c[0] == "google")
    assert "왕복 확인 230,000원 (네이버)" in msg and "편도 2장 460,000원" in msg and sent == []
    combo = [r for r in db.latest(w["id"], 10) if r["source"] == "combo"][0]
    assert combo["price"] == 460000
    cal = [r for r in db.latest(w["id"], 10) if r["source"] == "calendar"][0]
    assert "rtn=1" in cal["url"]


def test_place_search_choseong():
    from farehunt import places
    assert places.search("ㅇㅅㅋ")[0].code == "OSA"
    assert places.search("오사")[0].code == "OSA"
    assert places.search("tokyo")[0].code == "TYO"
    assert places.search("kix")[0].code == "KIX"
    assert places.search("ㄷㄴ")[0].code == "DAD"
    assert {p.country for p in places.search("일본", 20)} == {"일본"}
    assert places.search("ㅇㅂ")[0].country == "일본"          # country 초성
    assert places.fuzzy_find("ㅎㅋ", "후쿠오카") == 0
    assert places.describe("OSA") == "오사카 (OSA)" and places.describe("XYZ") == "XYZ"
    assert len({p.code for p in places.PLACES}) == len(places.PLACES)


def test_return_window_past_midnight(env):
    s, db, fake, eng, sent, opened = env
    dep = (dt.date.today() + dt.timedelta(days=30)).isoformat()
    ret = (dt.date.today() + dt.timedelta(days=32)).isoformat()
    nxt = (dt.date.today() + dt.timedelta(days=33)).isoformat()
    calls = []

    def sky(w, d, r):
        calls.append(("sky", r, w["return_hours"], w.get("_sky_max")))
        if r == nxt:   # 00:30 next day, cheaper
            return [Offer("skyscanner", 200000, d, r, url="late", depart_time=f"{d}T10:00:00", return_time=f"{r}T00:30:00")]
        return [Offer("skyscanner", 260000, d, r, url="eve", depart_time=f"{d}T10:00:00", return_time=f"{r}T19:00:00"),
                Offer("skyscanner", 150000, d, r, url="morning", depart_time=f"{d}T10:00:00", return_time=f"{r}T08:00:00")]

    def goo(w, d, r):
        calls.append(("google", r, w["return_hours"]))
        return [], {}
    fake.skyscanner, fake.google = sky, goo
    w = new_watch(mode="fixed", date_pairs=[[dep, ret]], outbound_hours=[9, 16], return_hours=[17, 1],
                  include_bag=False, sources={"google": True, "skyscanner": True, "naver": False})
    msg = eng.check_watch(w)
    assert ("sky", ret, [17, 23], None) in calls and ("sky", nxt, [0, 1], 10) in calls   # naver off -> sky fallback
    assert ("google", ret, [17, 23]) in calls and not any(c[0] == "google" and c[1] == nxt for c in calls)
    assert "200,000원" in msg            # next-day 00:30 return wins; 08:00 return filtered out
    best = [r for r in db.latest(w["id"], 10) if r["source"] == "best"][0]
    assert best["key"] == f"{dep}|{ret}" and best["ret"] == nxt


def test_return_past_midnight_migration(tmp_path):
    import json
    p = tmp_path / "s.json"
    p.write_text(json.dumps({"watches": [dict(new_watch(), id="keep", return_hours=[17, 23])]}))
    w = Settings(p).watches()[0]
    assert w["return_hours"] == [17, 1] and w["id"] == "keep"


def test_next_day_search_uses_naver_when_on(env):
    s, db, fake, eng, sent, opened = env
    dep = (dt.date.today() + dt.timedelta(days=30)).isoformat()
    ret = (dt.date.today() + dt.timedelta(days=32)).isoformat()
    nxt = (dt.date.today() + dt.timedelta(days=33)).isoformat()
    nav = []
    fake.naver = lambda w, d, r: nav.append(r) or []
    w = new_watch(mode="fixed", alt_airports=False, date_pairs=[[dep, ret]], return_hours=[17, 1],
                  sources={"google": False, "skyscanner": True, "naver": True})
    eng.check_watch(w)
    assert [x for x in nav if x] == [ret, nxt] and [c for c in fake.calls if c[0] == "sky"] == [("sky", dep, ret)]


def test_flight_numbers_and_pitch():
    from farehunt import airlines
    from farehunt.engine import Engine
    from farehunt.sources.base import make_leg
    from farehunt.sources import skyscanner, google
    items = [{"type": "itinerary", "price": 1, "legs": [{"origin": {"code": "KIX"}, "destination": {"code": "ICN"},
              "departure": "2027-02-07T07:40:00", "arrival": "2027-02-07T09:45:00", "carriers": [{"name": "피치항공"}],
              "segments": [{"flightNumber": "03701", "marketingCarrier": {"code": "03", "name": "피치항공"}}]}]}]
    leg = skyscanner.parse_flights(items, "2027-02-07", "")[0].extra["legs"][0]
    assert leg["flight"] == "MM 701"
    data = {"best_flights": [{"price": 1, "flights": [{"airline": "대한항공", "flight_number": "KE 730", "legroom": "33 in",
            "airplane": "Boeing 737", "departure_airport": {"id": "KIX", "time": "2027-02-07 10:30"},
            "arrival_airport": {"id": "ICN", "time": "2027-02-07 12:35"}}]}]}
    g = google.parse(data, "2027-02-07", "")[0][0].extra["legs"][0]
    assert g["legroom_in"] == 33 and airlines.pitch_text(g) == "좌석 간격 넓음 (33인치·84cm)"
    assert airlines.classify(29) == "좁음" and airlines.classify(31) == "평균" and airlines.classify(31.9) == "넓음" and airlines.parse_legroom("79 cm") == 31.1
    # Naver has no flight numbers: filled from another source's identical flight
    nav = Offer("naver", 1, "2027-02-07", "", extra={"legs": [make_leg("피치항공", "", "KIX", "ICN", "2027-02-07 07:40", "2027-02-07 09:45")]})
    sky = Offer("skyscanner", 2, "2027-02-07", "", extra={"legs": [dict(leg)]})
    Engine._enrich([nav, sky])
    assert nav.extra["legs"][0]["flight"] == "MM 701"
    alts = Engine.alternatives([nav, sky])
    assert len(alts) == 1 and alts[0]["price"] == 1     # same flight -> listed once, cheapest


def test_anim_helpers():
    from farehunt import anim
    assert anim.mix("#000000", "#ffffff", 0) == "#000000" and anim.mix("#000000", "#ffffff", 1) == "#ffffff"
    assert anim.mix("#ff0000", "#0000ff", 0.5) == "#800080"
    assert anim.ease_out(0) == 0 and anim.ease_out(1) == 1 and anim.ease_out(0.5) > 0.5


def test_flex_deal_prefers_cheaper_conditioned_combo(env):
    s, db, fake, eng, sent, opened = env
    from farehunt.sources.base import make_leg
    t = dt.date.today()
    for i in range(1, 40):
        d = (t + dt.timedelta(days=i)).isoformat()
        fake.cal_out[d] = 90000
        fake.cal_back[d] = 90000
    cheap = (t + dt.timedelta(days=20)).isoformat()
    fake.cal_out[cheap] = 30000
    fake.s_price = 300000                         # round trip
    back_day = (t + dt.timedelta(days=23)).isoformat()

    def nav(w, d, r):
        if r:
            return []
        if w["origin"] == "OSA":                  # return leg (reversed route)
            return [Offer("naver", 80000, d, "", airline="진에어", url="nb", depart_time=f"{d} 19:00",
                          extra={"legs": [make_leg("진에어", "LJ 1", "KIX", "ICN", f"{d} 19:00", f"{d} 21:00", 120)]})]
        return [Offer("naver", 70000, d, "", airline="진에어", url="no", depart_time=f"{d} 10:00",
                      extra={"legs": [make_leg("진에어", "LJ 2", "ICN", "KIX", f"{d} 10:00", f"{d} 12:00", 120)]})]
    fake.naver = nav
    w = new_watch(mode="flex", origin="SEL", destination="OSA", flex_days_ahead=30, flex_trip_min=3, flex_trip_max=3,
                  include_bag=True, return_hours=[17, 23], sources={"google": False, "skyscanner": True, "naver": True})
    eng.check_watch(w)
    msg = sent[-1][2]
    assert "150,000원</b>  편도 2장" in msg and "가는 편</b> 70,000원" in msg and "오는 편</b> 80,000원" in msg
    assert "같은 날짜 왕복 최저가는 380,000원" in msg   # 300,000 + estimated bags


def test_expected_price_and_signal():
    now = time.time()
    dep = (dt.date.today() + dt.timedelta(days=20)).isoformat()
    # prices rising ~3,000/day as departure nears: 30 days ago 200k -> today ~290k
    hist = [{"price": 200000 + i * 3000, "ts": now - (30 - i) * DAY} for i in range(30)]
    exp = detector.expected_by_days_left(hist, dep, 20)
    assert 270000 < exp < 300000
    # 260k today is below what is normal at 20 days out -> deal even though it is above the 30-day median
    v = detector.evaluate(255000, hist, 200000, 10, 40, expected=exp, days_left=20)
    assert v.tier == "deal" and "출발 20일 전 예상가" in v.reasons[0]
    daily = [(dt.date.today() - dt.timedelta(days=6 - i), 250000 + i * 4000) for i in range(7)]
    assert detector.buy_signal(daily, 280000, 15)["label"] == "지금 사는 걸 추천"
    daily2 = [(dt.date.today() - dt.timedelta(days=6 - i), 300000 - i * 4000) for i in range(7)]
    assert detector.buy_signal(daily2, 276000, 60)["label"] == "지금이 최저 수준"
    assert detector.buy_signal(daily2, 290000, 60)["label"] == "더 지켜봐도 돼요"


def test_value_pick():
    from farehunt import value
    from farehunt.sources.base import make_leg
    cheap = Offer("naver", 300000, "d", "r", extra={"legs": [
        make_leg("피치항공", "MM 1", "ICN", "KIX", "d 10:00", "d 14:00", 240, 1),
        make_leg("피치항공", "MM 2", "KIX", "ICN", "r 19:00", "r 21:00", 120, 0)]})
    nice = Offer("google", 318000, "d", "r", extra={"legs": [
        make_leg("대한항공", "KE 1", "ICN", "KIX", "d 10:00", "d 11:50", 110, 0, legroom_in=33),
        make_leg("대한항공", "KE 2", "KIX", "ICN", "r 19:00", "r 20:50", 110, 0, legroom_in=33)]})
    pk = value.pick([cheap, nice])
    assert pk and pk["offer"] is nice and pk["extra"] == 18000 and "직항" in pk["why"]
    pricey = Offer("google", 420000, "d", "r", extra={"legs": nice.extra["legs"]})
    assert value.pick([cheap, pricey]) is None          # too much more expensive


def test_seller_choice_and_self_transfer():
    from farehunt.sources import skyscanner
    agents = [{"name": "싼곳", "price": 300000, "rating": 2.9, "reviewCount": 20, "bookingUrl": "u1"},
              {"name": "항공사", "price": 306000, "isAirline": True, "bookingUrl": "u2"},
              {"name": "비싼곳", "price": 330000, "rating": 4.9, "reviewCount": 900, "bookingUrl": "u3"}]
    assert skyscanner.pick_agent(agents)["name"] == "항공사"           # +2% for airline direct
    items = [{"type": "itinerary", "price": 300000, "agents": agents, "isSelfTransfer": True, "legs": []}]
    o = skyscanner.parse_flights(items, "d", "r")[0]
    assert o.price == 306000 and o.agent == "항공사" and o.extra["self_transfer"]
    from farehunt.engine import Engine
    safe = Offer("google", 320000, "d", "r")
    assert Engine._best([o, safe]) is safe


def test_mega_confirmation(env):
    s, db, fake, eng, sent, opened = env
    dep = (dt.date.today() + dt.timedelta(days=30)).isoformat()
    ret = (dt.date.today() + dt.timedelta(days=34)).isoformat()
    w = new_watch(name="t", mode="fixed", date_pairs=[[dep, ret]], include_bag=False, nearby_days=0)
    seed_history(db, w["id"], f"{dep}|{ret}", 200000)
    fake.g_price, fake.s_price = 205000, 120000
    prices = iter([120000, 190000])                     # second (re-check) search no longer has it
    fake.skyscanner = lambda w_, d, r: [Offer("skyscanner", next(prices, 190000), d, r, url="s")]
    msg = eng.check_watch(w)
    assert "[특가 알림]" in msg and "재확인되지 않아" in sent[-1][2] and opened == []


def test_nearby_dates(env):
    s, db, fake, eng, sent, opened = env
    t = dt.date.today()
    dep, ret = (t + dt.timedelta(days=30)).isoformat(), (t + dt.timedelta(days=34)).isoformat()
    for i in range(20, 45):
        d = (t + dt.timedelta(days=i)).isoformat()
        fake.cal_out[d] = 100000
        fake.cal_back[d] = 100000
    fake.cal_out[(t + dt.timedelta(days=31)).isoformat()] = 60000
    w = new_watch(mode="fixed", date_pairs=[[dep, ret]], include_bag=False)
    nb = eng._nearby_dates(w, [(dep, ret)])
    assert nb[(dep, ret)]["dep"] == (t + dt.timedelta(days=31)).isoformat() and nb[(dep, ret)]["save"] == 40000


def test_effective_interval(env):
    s, db, fake, eng, sent, opened = env
    t = dt.date.today()
    w = new_watch(mode="fixed", date_pairs=[[(t + dt.timedelta(days=10)).isoformat(), (t + dt.timedelta(days=13)).isoformat()]],
                  interval_hours=12)
    assert eng.effective_interval(w) == 6.0                 # departure within 3 weeks -> twice as often
    w2 = dict(w, date_pairs=[[(t + dt.timedelta(days=90)).isoformat(), (t + dt.timedelta(days=93)).isoformat()]])
    assert eng.effective_interval(w2) == 18.0               # far off -> less often
    assert eng.effective_interval(dict(w2, adaptive=False)) == 12.0


def test_japanese_screen_text():
    from farehunt import i18n
    i18n.set_lang("ja")
    try:
        assert i18n.tr("감시 목록") == "監視リスト"
        assert i18n.tr("2/7(일) ~ 2/11(목)") == "2/7(日) ~ 2/11(木)"
        assert i18n.tr("281,000원") == "281,000ウォン"
        assert i18n.tr("서울 (SEL) → 오사카 (OSA)") == "ソウル (SEL) → 大阪 (OSA)"
        assert i18n.tr("12시간마다 (지금은 18시간)") == "12時間ごと (今は 18時間)"
    finally:
        i18n.set_lang("ko")
    assert i18n.tr("감시 목록") == "감시 목록"


def test_yen_in_japanese_mode():
    from farehunt import i18n
    i18n.set_lang("ja")
    i18n.FX["rate"] = 0.12
    try:
        assert i18n.tr("281,000원") == "281,000ウォン (¥33,720)"
        assert i18n.tr(i18n.NO_YEN + "281,000원") == i18n.NO_YEN + "281,000ウォン"
        assert i18n.yen(100000) == "¥12,000"
    finally:
        i18n.FX["rate"] = None
        i18n.set_lang("ko")


def test_error_fare_and_sudden_drop():
    now = time.time()
    hist = [{"price": 300000 + (i % 3) * 5000, "ts": now - (20 - i) * DAY} for i in range(20)]
    an = detector.anomaly(140000, hist, detector.daily_baseline(hist), 290000, now)
    assert an["kind"] == "error"
    v = detector.apply_anomaly(detector.Verdict(tier=None), an)
    assert v.tier == "mega" and v.flag == "error"
    recent = hist + [{"price": 300000, "ts": now - 3 * 3600}]
    an2 = detector.anomaly(240000, recent, 360000, 200000, now)   # -20% vs last two days
    assert an2["kind"] == "drop"
    assert detector.anomaly(295000, recent, 300000, 280000, now) is None


def test_drop_probability_and_weekday():
    p_far = detector.drop_probability([], 300000, 80)["p"]
    p_near = detector.drop_probability([], 300000, 7)["p"]
    assert p_far > p_near
    cal = {}
    t = dt.date(2027, 1, 4)                                   # a Monday
    for i in range(42):
        d = t + dt.timedelta(days=i)
        cal[d.isoformat()] = {"price": 80000 if d.weekday() == 1 else 100000}
    pat = detector.weekday_pattern(cal)
    assert pat["cheap"] == "화" and pat["cheap_pct"] > 10
    assert "화요일" in detector.weekday_text(pat, None)


def test_alt_airports_and_sale_link(env):
    s, db, fake, eng, sent, opened = env
    from farehunt import alt_airports
    assert [c[1] for c in alt_airports.combos("SEL", "KIX")][0] == "UKB"
    assert [c[0] for c in alt_airports.combos("SEL", "OSA")] == ["CJJ"]       # OSA already covers Kobe
    dep = (dt.date.today() + dt.timedelta(days=30)).isoformat()
    ret = (dt.date.today() + dt.timedelta(days=34)).isoformat()
    w = new_watch(origin="SEL", destination="OSA", mode="fixed", date_pairs=[[dep, ret]], include_bag=False,
                  sources={"naver": True})
    fake.naver = lambda w_, d, r: [Offer("naver", 150000 if {"UKB", "CJJ"} & {w_["origin"], w_["destination"]} else 260000,
                                         d, r, url="n")]
    alt = eng._alt_airport(w, dep, ret, 260000)
    assert alt and alt["code"] in ("UKB", "CJJ") and alt["save"] > 0
    s.set("watches", [dict(w, enabled=True, name="서울 오사카")])
    hits = eng.watches_for_sale(["제주항공 오사카 노선 특가 오픈!"])
    assert hits and hits[0]["name"] == "서울 오사카"
    assert not eng.watches_for_sale(["다낭 특가"])


def test_price_grade():
    now = time.time()
    hist = [{"price": 300000 + (i % 4) * 6000, "ts": now - (15 - i) * DAY} for i in range(15)]
    g = detector.price_grade(230000, hist, 300000)
    assert g["grade"] == 5 and g["label"] == "지금 사세요" and g["pos"] < 0.2
    assert detector.price_grade(306000, hist, 300000)["grade"] == 3
    assert detector.price_grade(330000, hist, 300000)["grade"] == 2
    bad = detector.price_grade(380000, hist, 300000, drop_prob={"p": 45})
    assert bad["grade"] == 1 and "45%" in bad["reason"] and bad["pos"] > 0.8
    assert detector.price_grade(300000, hist[:1])["grade"] == 0          # not enough history yet
    assert "●" in detector.grade_bar(g)


def test_target_holidays_calendar_update():
    from farehunt import holidays_kr_jp, updater
    now = time.time()
    hist = [{"price": 300000 + i * 3000, "ts": now - i * DAY} for i in range(20)]
    sug = detector.suggest_target(hist)
    assert sug and sug["price"] % 5000 == 0 and 300000 <= sug["price"] <= 312000
    assert detector.suggest_target(hist[:3]) is None
    assert "설날" in holidays_kr_jp.trip_text("2027-02-07", "2027-02-11")
    assert holidays_kr_jp.trip_text("2027-01-19", "2027-01-21") is None
    out = {"2027-03-01": {"price": 100000}, "2027-03-02": {"price": 90000}}
    back = {"2027-03-04": {"price": 80000}, "2027-03-05": {"price": 50000}, "2027-03-06": {"price": 70000}}
    g = detector.round_trip_grid(out, back, 3, 4)
    assert g["2027-03-01"] == {"price": 150000, "ret": "2027-03-05", "nights": 4}
    assert g["2027-03-02"]["price"] == 140000
    assert updater.is_newer({"version": "1.9.0", "url": "u"}, "1.8.9")
    assert not updater.is_newer({"version": "1.8.2", "url": "u"}, "1.8.2")


def test_scorecard_and_party(env):
    now = time.time()
    rows = []
    # buy verdict 10 days ago, price never fell -> hit; wait verdict 9 days ago, then fell -> hit
    rows.append({"watch_id": "a", "key": "k", "price": 200000, "ts": now - 10 * DAY, "detail": {"grade": {"grade": 5}}})
    rows.append({"watch_id": "a", "key": "k", "price": 205000, "ts": now - 8 * DAY, "detail": {}})
    rows.append({"watch_id": "b", "key": "k", "price": 300000, "ts": now - 9 * DAY, "detail": {"grade": {"grade": 1}}})
    rows.append({"watch_id": "b", "key": "k", "price": 250000, "ts": now - 6 * DAY, "detail": {}})
    rows.append({"watch_id": "b", "key": "k", "price": 240000, "ts": now - 1 * DAY, "detail": {"grade": {"grade": 4}}})
    sc = detector.scorecard(rows, now=now)
    assert sc["buy"] == [1, 1] and sc["wait"] == [1, 1] and sc["pending"] == 1
    s, db, fake, eng, sent, opened = env
    dep = (dt.date.today() + dt.timedelta(days=30)).isoformat()
    ret = (dt.date.today() + dt.timedelta(days=34)).isoformat()
    w = new_watch(mode="fixed", date_pairs=[[dep, ret]], include_bag=False, sources={"naver": True}, party_size=2)
    best = Offer("google", 250000, dep, ret)
    fake.naver = lambda w_, d, r: [Offer("naver", 250000 if w_.get("_search_adults", 1) == 1 else 280000, d, r, url="n")]
    pt = eng._party_check(w, best, dep, ret)
    assert pt["n"] == 2 and pt["diff"] == 30000
    assert eng._party_check(dict(w, party_size=0), best, dep, ret) is None


def test_feeds_and_patrol(env):
    from farehunt import feeds
    w = new_watch(origin="SEL", destination="OSA", enabled=True, name="서울 오사카")
    assert feeds.match("[제주항공] 인천-오사카 왕복 79,000원", [w])
    assert feeds.match("Seoul, South Korea to Osaka, Japan for only $89 roundtrip", [w])
    assert not feeds.match("오사카 맛집 추천", [w])                       # no fare-ish word, one end only
    assert not feeds.match("[Amazon.jp] SSD 1TB (jpy 20,908)", [w])
    assert feeds.is_urgent("ERROR FARE: Seoul to Osaka $60")
    rss = b'<?xml version="1.0"?><rss version="2.0"><channel><item><title>A to B $1</title><link>http://x/1</link></item></channel></rss>'
    assert feeds.parse(rss, "http://x/feed") == [{"title": "A to B $1", "link": "http://x/1"}]
    page = b'<a href="/service/board/jirum/1234567">[\xed\x95\xad\xea\xb3\xb5] \xec\x9d\xb8\xec\xb2\x9c-\xec\x98\xa4\xec\x82\xac\xec\xb9\xb4 79,000\xec\x9b\x90</a>'
    items = feeds.parse(page, "https://www.clien.net/service/board/jirum")
    assert items and items[0]["link"].startswith("https://www.clien.net/service/board/jirum/1234567")
    # patrol: Naver shows 20% under the last confirmed best -> full check requested
    s, db, fake, eng, sent, opened = env
    dep = (dt.date.today() + dt.timedelta(days=30)).isoformat()
    ret = (dt.date.today() + dt.timedelta(days=34)).isoformat()
    fw = new_watch(mode="fixed", date_pairs=[[dep, ret]], include_bag=False, sources={"naver": True}, enabled=True)
    s.set("watches", [fw])
    db.add_obs(fw["id"], f"{dep}|{ret}", "best", 300000, dep, ret, "u")
    fake.naver = lambda w_, d, r: [Offer("naver", 240000, d, r, url="n")]
    eng.patrol()
    assert eng.pop_patrol_hits() == [fw["id"]]


def test_cold_start_bait_holiday_tune_feedback(env):
    s, db, fake, eng, sent, opened = env
    now = time.time()
    # cold start: no own history, Google's history says ~300k -> 240k is cheap right away
    prior = [{"price": 300000 + (i % 3) * 5000, "ts": now - (30 - i) * DAY} for i in range(30)]
    g = detector.price_grade(240000, [], None, prior=prior)
    assert g["grade"] >= 4 and "구글" in g["reason"]
    assert detector.price_grade(240000, [])["grade"] == 0
    # bait: low-rated seller 30% under everyone else is not the best price
    from farehunt.engine import Engine
    a = Offer("skyscanner", 200000, "d", "r", agent="싼곳", extra={"agent_low": True})
    b = Offer("naver", 300000, "d", "r")
    Engine.mark_suspects([a, b])
    assert a.extra.get("suspect") and Engine._best([a, b]) is b
    c = Offer("skyscanner", 290000, "d", "r", extra={"agent_low": True})
    Engine.mark_suspects([c, b])
    assert not c.extra.get("suspect")                       # only 3% cheaper: fine
    # auto-tuned threshold: many alerts -> stricter
    w = new_watch(deal_pct=15, mega_pct=40, alerts_target=2)
    for i in range(6):
        db.add_alert(w["id"], f"k{i}", "deal", 1, "t", "m", "u")
    assert eng.deal_pct(w) == 18
    assert eng.deal_pct(dict(w, alerts_target=0)) == 15
    # feedback: two 👎 on the same airline mute ordinary deal alerts for it
    for i in range(2):
        aid = db.add_alert(w["id"], f"f{i}", "deal", 1, "t", "m", "u")
        db.add_alert_meta(aid, w["id"], "피치항공", 10, "deal")
        db.set_vote(aid, -1)
    assert eng.muted(w, "피치항공", 15) and not eng.muted(w, "대한항공", 15)
    rule = eng.mute_rules(w)[0]
    db.clear_votes(w["id"], rule["field"], rule["value"])
    assert not eng.muted(w, "피치항공", 15)


def test_explore_and_origin_posts(env):
    from farehunt import feeds
    assert feeds.match_origin("[티웨이] 인천-다낭 왕복 15만원 특가") == "KR"
    assert feeds.match_origin("Tokyo, Japan to Honolulu for only $280 roundtrip") == "JP"
    assert feeds.match_origin("서울우유 1L 2,000원") is None
    assert feeds.match_origin("[Amazon.jp] SSD 1TB (jpy 20,908)") is None
    s, db, fake, eng, sent, opened = env
    s.set("serpapi_key", "k")
    s.set("explore_origins", ["ICN"])
    import farehunt.engine as E
    prices = iter([300000, 310000, 305000, 200000])
    orig = E.google.explore
    E.google.explore = lambda key, org, cur="KRW": [{"code": "BKK", "name": "방콕", "country": "태국", "price": next(prices),
                                                     "dep": "2027-03-01", "ret": "2027-03-06", "stops": 0, "airline": "X",
                                                     "duration": 300, "link": "http://g"}]
    try:
        for _ in range(3):
            eng.explore()
        n0 = len(sent)
        eng.explore()                                   # 200k vs ~305k usual -> alert
        assert len(sent) == n0 + 1 and "방콕" in sent[-1][2]
        assert eng.explore_snapshot("ICN")[0]["pct"] > 30
    finally:
        E.google.explore = orig


def test_compact_keeps_daily_lows(env):
    s, db, fake, eng, sent, opened = env
    old = time.time() - 120 * DAY
    for i, p in enumerate([300000, 280000, 310000]):          # same old day: keep only 280k
        db.add_obs("w", "k", "best", p, "d", "r", "u", None, old + i * 60)
    db.add_obs("w", "k", "best", 290000, "d", "r", "u", None, old + 2 * DAY)
    db.add_obs("w", "k", "best", 270000, "d", "r", "u")          # recent: untouched
    assert db.compact(90) == 2
    left = sorted(r["price"] for r in db._all("SELECT price FROM observations WHERE watch_id='w'"))
    assert left == [270000, 280000, 290000]
    assert db.all_time_min("w", "k", "best") == 270000


def test_drop_hours_and_sale_seasons(env):
    from farehunt import sale_seasons
    base = time.mktime(dt.datetime(2026, 11, 3, 9, 0).timetuple())        # a Tuesday, 09:00 local
    rows = []
    for wk in range(10):                                                 # every Tuesday 09-10 the price falls
        t0 = base + wk * 7 * DAY
        rows += [{"watch_id": "w", "key": f"k{wk}", "source": "patrol", "price": 300000, "ts": t0 - 1800},
                 {"watch_id": "w", "key": f"k{wk}", "source": "patrol", "price": 270000, "ts": t0 + 1800}]
    info = detector.drop_hours(rows)
    assert info["events"] == 10 and (1 * 24 + 8) in info["hot"]
    assert detector.hot_hours_text(info).startswith("화 08~10시")
    assert sale_seasons.airline_in("[진에어] 2027 상반기 진마켓 오픈") == "진에어"
    assert sale_seasons.airline_in("진에어 기내식 후기") is None
    st = sale_seasons.status("진에어", [], dt.date(2027, 1, 20))
    assert st["soon"] and st["start"] == "2027-01-23"
    assert sale_seasons.status("제주항공", [], dt.date(2027, 7, 10))["active"]
    s, db, fake, eng, sent, opened = env
    db.add_sale_event("제주항공", "feeds", "x")
    db.add_sale_event("제주항공", "feeds", "y")                          # same day: stored once
    assert len(db.sale_events()["제주항공"]) == 1


def test_blocked_feed_is_paused(env):
    from farehunt import feeds
    s, db, fake, eng, sent, opened = env
    s.set("feeds", [{"name": "막힌곳", "url": "http://blocked/feed", "enabled": True}])
    calls = []

    def fetch(url, timeout=20):
        calls.append(url)
        raise feeds.Blocked("HTTP 403")
    orig = feeds.fetch
    feeds.fetch = fetch
    try:
        eng.check_feeds()
        eng.check_feeds()                       # paused: not requested again
    finally:
        feeds.fetch = orig
    assert calls == ["http://blocked/feed"]
    assert s.get("feed_paused")["http://blocked/feed"]["name"] == "막힌곳"
    assert "feeds" not in db.source_stats(7)    # not counted as a failure


def test_first_day_verdict_and_manual_result(env):
    now = time.time()
    prior = [{"price": 300000, "ts": now - i * DAY} for i in range(1, 30)]
    v = detector.evaluate(240000, [], None, 15, 40, prior=prior)
    assert v.tier == "deal" and "구글 가격 기록" in v.reasons[0]
    s, db, fake, eng, sent, opened = env
    dep = (dt.date.today() + dt.timedelta(days=30)).isoformat()
    ret = (dt.date.today() + dt.timedelta(days=34)).isoformat()
    w = new_watch(mode="fixed", date_pairs=[[dep, ret]], include_bag=False, enabled=True)
    s.set("watches", [w])
    eng.check_watch(w)
    n0 = len(sent)
    eng.send_check_result(w)
    assert len(sent) == n0 + 1 and "확인 결과" in sent[-1][2]


def test_feed_matching_ignores_brands():
    from farehunt import feeds
    w = new_watch(origin="SEL", destination="OSA", enabled=True, name="서울 오사카")
    assert not feeds.match("[서울우유공식몰] 클릭유 1A등급 우유 950ml x 8개(21,600원/무배)", [w])
    assert not feeds.match("[쿠팡] 오사카 라멘 밀키트 12,900원", [w])
    assert feeds.match("[제주항공] 인천-오사카 왕복 79,000원", [w])
    assert feeds.match("서울출발 오사카행 특가 9만원", [w])
    assert feeds.match("Seoul to Osaka $89 roundtrip", [w])
    assert feeds.match_origin("[서울우유공식몰] 우유 21,600원") is None


def test_update_relaunch_env(monkeypatch):
    from farehunt import updater
    monkeypatch.setenv("_MEIPASS2", "C:/x")
    monkeypatch.setenv("_PYI_APPLICATION_HOME_DIR", "C:/x")
    env = updater.clean_env()
    assert "_MEIPASS2" not in env and "_PYI_APPLICATION_HOME_DIR" not in env
    assert env["PYINSTALLER_RESET_ENVIRONMENT"] == "1"


def test_update_picks_installer_only_when_installed(monkeypatch):
    from farehunt import updater

    class R:
        status_code = 200

        def json(self):
            return {"tag_name": "v9.0.0.1", "html_url": "x", "assets": [
                {"name": "FAREHUNT.exe", "browser_download_url": "u/portable", "size": 1},
                {"name": "FAREHUNT_Setup.exe", "browser_download_url": "u/setup", "size": 2}]}
    monkeypatch.setattr(updater.requests, "get", lambda *a, **k: R())
    monkeypatch.setattr(updater, "installed", lambda: False)
    assert updater.latest()["url"] == "u/portable"
    monkeypatch.setattr(updater, "installed", lambda: True)
    i = updater.latest()
    assert i["url"] == "u/setup" and i["setup"]


def test_fixed_mode_one_way_combo(env, monkeypatch):
    s, db, fake, eng, sent, opened = env
    dep = (dt.date.today() + dt.timedelta(days=30)).isoformat()
    ret = (dt.date.today() + dt.timedelta(days=34)).isoformat()
    w = new_watch(name="kix", mode="fixed", date_pairs=[[dep, ret]], include_bag=False,
                  sources={"google": False, "skyscanner": False, "naver": True})

    def naver(ww, d, r):
        if r:
            return [Offer("naver", 300000, d, r, url="https://rt")]
        return [Offer("naver", 120000 if d == dep else 110000, d, "", url=f"https://ow/{d}",
                      depart_time=f"{d}T12:00:00" if d == dep else f"{d}T18:00:00")]
    monkeypatch.setattr(fake, "naver", naver)
    msg = eng.check_watch(w)
    assert "편도 2장" in msg
    rows = [r for r in db.latest(w["id"], 50) if r["source"] == "combo"]
    assert rows and rows[0]["price"] == 230000 and rows[0]["key"] == f"{dep}|{ret}"


def test_bag_fee_from_japan_in_yen():
    from farehunt import baggage
    t = baggage.DEFAULT_BAG_FEES
    # Air Seoul: 40,000 won from Korea, 4,000 yen from Japan (at 9.5 won/yen = 38,000)
    total, known = baggage.bag_total(["에어서울", "에어서울"], "", 2, 1, t, ["ICN", "KIX"], {"JPY": 9.5})
    assert known and total == 40000 + 38000
    assert baggage.bag_total(["진에어"], "", 1, 1, t, ["UKB"])[0] == 0
    txt = baggage.table_to_text(t)
    assert "에어서울 = 40000 / 일본 출발 4,000엔" in txt
    back = baggage.text_to_table(txt, t)
    assert [r for r in back if r["name"] == "에어서울"][0]["fee_jp"] == "4000 JPY"
    old = [{"name": "에어서울", "aliases": [], "fee": 42000}]
    m = baggage.merge_defaults(old)
    assert m[0]["fee"] == 42000 and m[0]["fee_jp"] == "4000 JPY"


def test_japan_site_price(env, monkeypatch):
    s, db, fake, eng, sent, opened = env
    s.set("serpapi_key", "k")
    s.set("fx_krw_jpy", 0.1)                         # 1 yen = 10 won
    dep = (dt.date.today() + dt.timedelta(days=30)).isoformat()
    ret = (dt.date.today() + dt.timedelta(days=34)).isoformat()
    w = new_watch(name="osaka", origin="OSA", destination="SEL", mode="fixed", date_pairs=[[dep, ret]],
                  include_bag=False, sources={"google": True, "skyscanner": False, "naver": False})
    fake.g_price = 300000
    fake.google_jp = lambda ww, d, r: ([Offer("google", 25000, d, r, url="https://jp")], {})
    msg = eng.check_watch(w)
    assert "일본 사이트" in msg and "50,000원 쌈" in msg
    assert any("일본 사이트가" in a[2] for a in sent)
    n = len(sent)
    eng.check_watch(w)                                # throttled: no second Japanese search / alert
    assert len(sent) == n


def test_telegram_commands(env):
    from farehunt import tgcmd
    s, db, fake, eng, sent, opened = env
    assert tgcmd.parse("/check@FareBot 오사카") == ("check", "오사카")
    assert tgcmd.parse("상태") == ("status", "")
    assert tgcmd.parse("오늘 날씨") == (None, "")

    class Sched:
        paused = False
        running_id = None
        ran = []

        def run_now(self, wid, manual=False):
            self.ran.append((wid, manual))

        def _interval(self, w):
            return 12
    w = new_watch(name="오사카→서울 2월", mode="fixed", date_pairs=[])
    s.set("watches", [w])
    sc = Sched()
    t = tgcmd.TelegramCommands(s, db, sc, eng)
    replies = []
    t.reply = replies.append
    t.handle("/check 오사카")
    assert sc.ran == [(w["id"], True)] and "확인 시작" in replies[-1]
    t.handle("정지")
    assert sc.paused and "일시정지" in replies[-1]
    t.handle("/status")
    assert "오사카→서울 2월" in replies[-1] and "일시정지" in replies[-1]
    t.handle("/resume")
    assert not sc.paused


def test_archive_past_watches(tmp_path):
    s = Settings(tmp_path / "s.json")
    w1 = new_watch(name="old", mode="fixed", date_pairs=[["2027-02-07", "2027-02-11"]])
    w2 = new_watch(name="half", mode="fixed", date_pairs=[["2027-02-07", "2027-02-11"], ["2027-03-01", "2027-03-04"]])
    w3 = new_watch(name="flex", mode="flex")
    s.set("watches", [w1, w2, w3])
    assert s.archive_past("2027-02-10") == ["old"]
    ws = {w["name"]: w for w in s.watches()}
    assert ws["old"]["archived"] and not ws["old"]["enabled"]
    assert ws["half"]["date_pairs"] == [["2027-03-01", "2027-03-04"]] and not ws["half"].get("archived")
    assert not ws["flex"].get("archived")
    assert s.archive_past("2027-02-10") == []


def test_mega_opens_seller_booking_page(env, monkeypatch):
    s, db, fake, eng, sent, opened = env
    dep = (dt.date.today() + dt.timedelta(days=30)).isoformat()
    w = new_watch(name="t", mode="fixed", date_pairs=[[dep, ""]], include_bag=False, return_hours=None,
                  outbound_hours=None, sources={"google": True, "skyscanner": False, "naver": False})
    seed_history(db, w["id"], f"{dep}|", 200000)
    fake.g_price = 100000
    orig = fake.google
    def g(ww, d, r):
        offers, ins = orig(ww, d, r)
        for o in offers:
            o.extra["booking_token"] = "TOK"
        return offers, ins
    monkeypatch.setattr(fake, "google", g)
    fake.google_booking = lambda ww, o: {"name": "제주항공", "url": "https://www.google.com/travel/clk/f",
                                         "post": "u=abc&x=1"}
    eng.check_watch(w)
    assert opened and opened[0].startswith("file:///") and opened[0].endswith("farehunt_booking.html")
    rest = opened[0][len("file:///"):]
    page = open(rest if ":" in rest[:3] else "/" + rest, encoding="utf-8").read()
    assert 'name="u" value="abc"' in page and "clk/f" in page


def test_buy_deadline_and_curve():
    from farehunt import detector
    today_ = dt.date(2027, 1, 1)
    d = detector.buy_deadline({}, "2027-03-01", today_)
    assert d["lead"] == 21 and d["date"] == "2027-02-08" and "까지 사세요" in d["text"]
    assert detector.buy_deadline({}, "2027-01-10", today_)["days_until"] < 0
    # learned: fares +20% inside 2 weeks, flat before
    rows = []
    for k in range(6):
        dep = dt.date(2027, 3, 1 + k)
        for dl in range(0, 70, 2):
            ts = time.mktime((dep - dt.timedelta(days=dl)).timetuple()) + 3600
            rows.append({"watch_id": "w", "key": str(k), "depart": dep.isoformat(), "ts": ts,
                         "price": 120000 if dl <= 13 else 100000})
    c = detector.rise_curve(rows)
    d2 = detector.buy_deadline(c, "2027-03-01", today_)
    assert d2["lead"] == 14 and d2["basis"] == "감시 기록" and round(d2["pct"]) == 20


def test_bucket_steps():
    from farehunt import detector
    now = time.time()
    s = [(now - 5 * DAY, 100000), (now - 4 * DAY, 100000), (now - 3 * DAY, 112000), (now - 1 * DAY, 125000)]
    st = detector.bucket_steps(s, now=now)
    assert st["steps"] == 2 and st["added"] == 25000
    assert detector.bucket_steps([(now - DAY, 100000), (now, 120000), (now + 1, 100000)], now=now + 2) is None


def test_selling_detected_in_check(env, monkeypatch):
    s, db, fake, eng, sent, opened = env
    from farehunt.sources.base import make_leg
    dep = (dt.date.today() + dt.timedelta(days=30)).isoformat()
    w = new_watch(name="t", mode="fixed", date_pairs=[[dep, ""]], include_bag=False, outbound_hours=None,
                  return_hours=None, sources={"google": True, "skyscanner": False, "naver": False})
    price = {"v": 100000}

    def g(ww, d, r):
        return [Offer("google", price["v"], d, r, url="https://g",
                      extra={"legs": [make_leg(airline="진에어", flight="LJ 281")]})], {}
    monkeypatch.setattr(fake, "google", g)
    eng.check_watch(w)
    price["v"] = 115000
    eng.check_watch(w)
    row = db.latest_best_key(w["id"], f"{dep}|")
    d = json.loads(row["detail"])
    assert d["selling"]["steps"] == 1 and "LJ281" in d["selling"]["text"]
    assert d["deadline"]["lead"] in (21, 35)


def test_sellers_compare_in_alert(env, monkeypatch):
    s, db, fake, eng, sent, opened = env
    dep = (dt.date.today() + dt.timedelta(days=30)).isoformat()
    w = new_watch(name="t", mode="fixed", date_pairs=[[dep, ""]], include_bag=False, outbound_hours=None,
                  return_hours=None, auto_open_on_mega=False,
                  sources={"google": True, "skyscanner": False, "naver": False})
    seed_history(db, w["id"], f"{dep}|", 200000)
    fake.g_price = 100000
    orig = fake.google

    def g(ww, d, r):
        offers, ins = orig(ww, d, r)
        for o in offers:
            o.extra["booking_token"] = "TOK"
        return offers, ins
    monkeypatch.setattr(fake, "google", g)
    fake.google_sellers = lambda ww, o: [
        {"name": "트립닷컴", "price": 96000, "airline": False, "url": "u", "post": ""},
        {"name": "제주항공", "price": 100000, "airline": True, "url": "u2", "post": ""}]
    eng.check_watch(w)
    msg = sent[-1][2]
    assert "제주항공 직판 100,000원" in msg and "트립닷컴 96,000원" in msg and "여행사가 4,000원 쌈" in msg


def test_forecast_band_and_render():
    from farehunt import chart, detector
    today_ = dt.date.today()
    dep = (today_ + dt.timedelta(days=20)).isoformat()
    daily = [(today_ - dt.timedelta(days=k), 100000 + k * 100) for k in range(10, -1, -1)]
    fc = detector.forecast(daily, dep, {}, False, 14)
    assert len(fc) == 15 and fc[0][1] == daily[-1][1]
    assert fc[-1][1] > fc[0][1]                 # inside 3 weeks of departure: expected to rise
    assert all(lo <= mid <= hi for _, mid, lo, hi in fc)
    img = chart.render({"a": daily}, "t", forecast={"a": fc}, scale=1)
    assert img.size == (960, 440)


def test_flight_sig_without_numbers():
    from farehunt.engine import Engine
    from farehunt.sources.base import make_leg
    o = Offer("naver", 1, "2027-02-07", "", extra={"legs": [make_leg(airline="진에어", dep="07:40")]})
    assert Engine.flight_sig(o) == "진에어 07:40@2027-02-07"
    o2 = Offer("google", 1, "2027-02-07", "", extra={"legs": [make_leg(airline="진에어", flight="LJ 281",
                                                                       dep="2027-02-07T07:40")]})
    assert Engine.flight_sig(o2) == "LJ281@2027-02-07"


def test_relax_suggestion(env, monkeypatch):
    s, db, fake, eng, sent, opened = env
    dep = (dt.date.today() + dt.timedelta(days=30)).isoformat()
    w = new_watch(name="t", mode="fixed", date_pairs=[[dep, ""]], include_bag=False, outbound_hours=[9, 16],
                  return_hours=None, sources={"google": True, "skyscanner": False, "naver": False})

    def g(ww, d, r):
        return [Offer("google", 200000, d, r, url="a", depart_time=f"{d}T10:00"),
                Offer("google", 150000, d, r, url="b", depart_time=f"{d}T07:30", airline="피치항공")], {}
    monkeypatch.setattr(fake, "google", g)
    eng.check_watch(w)
    d_ = json.loads(db.latest_best_key(w["id"], f"{dep}|")["detail"])
    assert d_["price"] == 200000
    assert d_["relax"]["save"] == 50000 and "가는 편을 7시대" in d_["relax"]["text"]


def test_extra_fees_change_best(env, monkeypatch):
    s, db, fake, eng, sent, opened = env
    from farehunt import baggage
    s.set("extra_fees", baggage.text_to_fees("트립닷컴 = 15000 예약당\n# 메모\n진에어 = 5,000원 편도당"))
    assert baggage.fees_to_text(s.get("extra_fees")).splitlines()[0] == "트립닷컴 = 15000 예약당"
    dep = (dt.date.today() + dt.timedelta(days=30)).isoformat()
    w = new_watch(name="t", mode="fixed", date_pairs=[[dep, ""]], include_bag=False, outbound_hours=None,
                  return_hours=None, sources={"google": True, "skyscanner": False, "naver": False})

    def g(ww, d, r):
        return [Offer("google", 100000, d, r, url="a", agent="Trip.com 트립닷컴"),
                Offer("google", 108000, d, r, url="b", agent="대한항공", airline="대한항공")], {}
    monkeypatch.setattr(fake, "google", g)
    eng.check_watch(w)
    d_ = json.loads(db.latest_best_key(w["id"], f"{dep}|")["detail"])
    assert d_["price"] == 108000 and d_["agent"] == "대한항공"


def test_fuel_parse_and_advice():
    from farehunt import fuel
    page = ("<td>~ 499</td><td>인천-선양, 후쿠오카</td><td>55,600원</td><td>50,800원</td>"
            "<td>500 ~ 999</td><td>인천-나리타, 오사카 / 김포-하네다</td><td>76,000원</td><td>69,500원</td>")
    got = fuel.parse(page)
    assert got == {"short": (55600, 50800), "japan": (76000, 69500)}
    info = {"month": "2027-01", "japan": [69500, 76000], "short": [50800, 55600]}
    a = fuel.advice(info, "OSA", True, dt.date(2026, 12, 20))
    assert a["up"] and a["per_person"] == 13000 and "12/31까지" in a["text"]
    assert fuel.advice(info, "OSA", True, dt.date(2027, 1, 2)) is None
    down = fuel.advice({"month": "2027-01", "japan": [76000, 69500]}, "OSA", False, dt.date(2026, 12, 20))
    assert not down["up"] and "1/1 이후" in down["text"]
    assert fuel.notice_url(dt.date(2027, 1, 1)).endswith("/2027/2701-infuel")
