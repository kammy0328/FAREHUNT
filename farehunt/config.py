"""Settings and watch definitions, stored as JSON in %APPDATA%/FAREHUNT."""
from __future__ import annotations

import copy
import json
import os
import threading
import uuid
from pathlib import Path

APP_NAME = "FAREHUNT"
VERSION = "1.20.1"


def app_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / ".config")
    p = Path(base) / APP_NAME
    p.mkdir(parents=True, exist_ok=True)
    return p


SETTINGS_PATH = app_dir() / "settings.json"
DB_PATH = app_dir() / "history.db"

# City codes -> airports (Google Flights needs airport codes; Skyscanner/Naver accept city codes)
CITY_AIRPORTS = {
    "OSA": "KIX,ITM",
    "SEL": "ICN,GMP",
    "TYO": "NRT,HND",
    "NGO": "NGO",
    "FUK": "FUK",
    "SPK": "CTS",
    "OKA": "OKA",
    "PUS": "PUS",
    "BKK": "BKK,DMK",
    "TPE": "TPE,TSA",
    "SHA": "PVG,SHA",
    "BJS": "PEK,PKX",
    "LON": "LHR,LGW,STN,LTN",
    "PAR": "CDG,ORY",
    "NYC": "JFK,EWR,LGA",
}


def airports_for(code: str) -> str:
    code = code.strip().upper()
    return CITY_AIRPORTS.get(code, code)


def new_watch(**kw) -> dict:
    w = {
        "id": uuid.uuid4().hex[:10],
        "name": "새 감시",
        "enabled": True,
        "origin": "OSA",
        "destination": "SEL",
        # "fixed": specific date pairs / "flex": always-on scan of the next N days
        "mode": "fixed",
        "date_pairs": [],            # [["2027-02-07", "2027-02-11"], ...]; return "" = one-way
        "flex_days_ahead": 90,
        "flex_trip_min": 3,
        "flex_trip_max": 6,
        "adults": 1,
        "nonstop_only": False,
        "outbound_hours": [9, 16],    # outbound departs 09:00~16:59 (None = any time)
        "return_hours": [17, 1],      # return departs 17:00~ next day 01:59 (end < start = past midnight)
        "include_bag": True,          # compare prices with 1 checked bag per person each way
        "target_price": 0,            # KRW, 0 = off. At/below this = 역대급 alert
        "deal_pct": 15,               # % below recent median -> 특가
        "mega_pct": 30,               # % below recent median and new all-time low -> 역대급
        "sources": {"google": True, "skyscanner": True, "naver": True},
        "interval_hours": 12,
        "adaptive": True,          # check more often near departure / when prices move
        "nearby_days": 2,
        "alt_airports": True,
        "party_size": 2,
        "alerts_target": 4,        # deal alerts a month; the deal % is nudged daily toward it (0 = fixed %)           # on a good price, re-check that it holds for this many people (0 = off)      # also compare a nearby airport (e.g. Cheongju, Kobe) once a day via Naver          # fixed dates: also look at ±2 days (one-way calendars)
        "auto_open_on_mega": True,
        "note": "",
    }
    w.update(kw)
    return w


def default_watches() -> list[dict]:
    return [
        new_watch(
            name="서울→오사카 상시 (역대급 특가)",
            origin="SEL", destination="OSA", mode="flex",
            flex_days_ahead=90, flex_trip_min=3, flex_trip_max=6,
            deal_pct=20, mega_pct=35, interval_hours=24,
            outbound_hours=[9, 16], return_hours=[17, 1],
            sources={"google": True, "skyscanner": True, "naver": True},
            note="앞으로 90일 출발 왕복을 매일 훑어서 평소보다 크게 싼 날짜가 나오면 알림",
        ),
        new_watch(
            name="오사카→서울 2월 일정",
            origin="OSA", destination="SEL", mode="fixed",
            date_pairs=[["2027-02-07", "2027-02-11"], ["2027-02-20", "2027-02-23"]],
            outbound_hours=[9, 16], return_hours=[17, 1], interval_hours=12,
            sources={"google": True, "skyscanner": True, "naver": True},
            note="가는 편 09~16시, 귀국편 17시~다음날 01시 출발 · 위탁수하물 포함 가격",
        ),
    ]


DEFAULT_SALE_PAGES = [
    {"name": "투어비스 LCC 특가 달력", "url": "https://tourvis.com/promotions/air/air-weekday-special-sale", "enabled": True},
    {"name": "피치항공 (한국어, 화면 구조상 문구를 못 읽을 수 있음)", "url": "https://www.flypeach.com/kr", "enabled": False},
]

DEFAULT_SETTINGS = {
    "serpapi_key": "",
    "apify_token": "",
    "apify_actor": "topapi~skyscanner-scraper",
    "telegram_token": "",
    "telegram_chat_id": "",
    "toast": True,
    "currency": "KRW",
    "market": "KR",
    "sale_keywords": ["특가", "세일", "SALE", "Sale", "프로모션", "할인", "セール"],
    "sale_interval_hours": 3,
    "sale_pages": DEFAULT_SALE_PAGES,
    "watches": None,  # filled with default_watches() on first run
    "start_minimized": False,
    "realert_hours": 12,
    "ui_scale": 1.0,
    "summary_enabled": True,
    "summary_hour": 9,
    "bag_fees": None,  # filled with baggage.DEFAULT_BAG_FEES on first run
}


SKY_RESULTS_PER_SEARCH = 25
SKY_FIXED_EVERY_H = 20     # fixed dates: a fresh Skyscanner search at most this often (unless a deal is hot)
NEXT_DAY_SKY_RESULTS = 10   # extra search for just-after-midnight returns (few flights)
APIFY_PER_ROW = 0.0009      # topapi~skyscanner-scraper itinerary row
APIFY_PER_DAY = 0.001       # calendar price-day row
SERPAPI_FREE = 250


def calendar_donor(w: dict, others: list[dict] | None) -> dict | None:
    """Another enabled flex watch (with Skyscanner) on the same route, either direction, whose daily
    one-way calendars already cover this watch's nearby dates - so they cost nothing extra."""
    for o in others or []:
        if o is w or o.get("id") == w.get("id") or o.get("mode") != "flex" or not o.get("enabled"):
            continue
        if not o.get("sources", {}).get("skyscanner"):
            continue
        if {o["origin"], o["destination"]} == {w["origin"], w["destination"]}:
            return o
    return None


def estimate_monthly(w: dict, others: list[dict] | None = None) -> dict:
    """Rough monthly usage of one watch: Google searches and Apify dollars."""
    runs = 30 * 24 / max(float(w.get("interval_hours") or 1), 0.5)
    src = w.get("sources", {})
    if w.get("mode") == "flex":
        days = int(w.get("flex_days_ahead", 90))
        first = (days * 2 + int(w.get("flex_trip_max", 6))) * APIFY_PER_DAY
        # monitor mode: only changed days are billed; assume ~35% change per day + a few confirm searches
        usd = first + (runs - 1) * days * 2 * 0.35 * APIFY_PER_DAY + 4 * SKY_RESULTS_PER_SEARCH * APIFY_PER_ROW
        g = 4 + int(runs * 2)   # one-way combo: outbound + return each run
        return {"google": g if src.get("google") else 0, "apify_usd": round(usd, 2) if src.get("skyscanner") else 0}
    pairs = max(len(w.get("date_pairs") or []), 1)
    g = int(runs * pairs) if src.get("google") else 0
    per = SKY_RESULTS_PER_SEARCH
    rh = w.get("return_hours")
    if rh and int(rh[0]) > int(rh[1]) and not src.get("naver"):   # next-day search falls back to Skyscanner
        per += NEXT_DAY_SKY_RESULTS
    sky_runs = min(runs, 30 * 24 / SKY_FIXED_EVERY_H)      # Skyscanner results are reused for a day
    usd = sky_runs * pairs * per * APIFY_PER_ROW if src.get("skyscanner") else 0
    if src.get("skyscanner") and int(w.get("nearby_days", 2)) > 0 and not calendar_donor(w, others):
        # own one-way calendars around the dates, refreshed once a day in monitor mode (changed days only)
        span = 2 * (len(w.get("date_pairs") or []) * (2 * int(w.get("nearby_days", 2)) + 1))
        usd += (span + 29 * span * 0.35) * APIFY_PER_DAY
    return {"google": g, "apify_usd": round(usd, 2)}


def backup_before_upgrade(keep: int = 5) -> Path | None:
    """Copy settings.json + history.db to backups/ when a new app version runs for the first time.

    Price history, alerts and watches live in %APPDATA%\\FAREHUNT, not next to the exe, so replacing the
    exe never deletes them. This is an extra safety net in case a future version changes something.
    Must run before the database is opened.
    """
    import shutil
    import time as _t
    marker = app_dir() / "last_version.txt"
    last = marker.read_text(encoding="utf-8").strip() if marker.exists() else ""
    if last == VERSION:
        return None
    dest = None
    if SETTINGS_PATH.exists() or DB_PATH.exists():
        dest = app_dir() / "backups" / f"{last or 'old'}_{_t.strftime('%Y%m%d_%H%M%S')}"
        dest.mkdir(parents=True, exist_ok=True)
        for f in (SETTINGS_PATH, DB_PATH):
            if f.exists():
                shutil.copy2(f, dest / f.name)
        olds = sorted((app_dir() / "backups").iterdir(), key=lambda p: p.stat().st_mtime)
        for o in olds[:-keep]:
            shutil.rmtree(o, ignore_errors=True)
    marker.write_text(VERSION, encoding="utf-8")
    return dest


class Settings:
    """Thread-safe JSON-backed settings."""

    def __init__(self, path: Path = SETTINGS_PATH):
        self.path = path
        self._lock = threading.RLock()
        self.data = copy.deepcopy(DEFAULT_SETTINGS)
        self.load()

    def load(self):
        with self._lock:
            if self.path.exists():
                try:
                    stored = json.loads(self.path.read_text(encoding="utf-8"))
                    self.data.update(stored)
                except Exception:
                    pass
            if not self.data.get("watches"):
                self.data["watches"] = default_watches()
            # NOTE: never change a watch's id in a migration again; history and calendar are keyed by it.
            if not self.data.get("migrated_flex_sel_osa"):  # v1.1.1: always-on watch is Seoul -> Osaka
                for w in self.data["watches"]:
                    if (w.get("mode") == "flex" and w.get("origin") == "OSA" and w.get("destination") == "SEL"
                            and w.get("name", "").startswith("오사카↔서울 상시")):
                        w.update(origin="SEL", destination="OSA", name="서울→오사카 상시 (역대급 특가)",
                                 id=uuid.uuid4().hex[:10])  # new id -> fresh calendar and history
                self.data["migrated_flex_sel_osa"] = True
            if not self.data.get("migrated_return_past_midnight"):  # v1.3.1, ids untouched
                for w in self.data["watches"]:
                    if w.get("return_hours") == [17, 23]:
                        w["return_hours"] = [17, 1]
                self.data["migrated_return_past_midnight"] = True
            if not self.data.get("migrated_flex_google"):  # v1.4: Google also checks flex deals (only on deals)
                for w in self.data["watches"]:
                    if w.get("mode") == "flex":
                        w.setdefault("sources", {})["google"] = True
                self.data["migrated_flex_google"] = True
            from .baggage import merge_defaults
            self.data["bag_fees"] = merge_defaults(self.data.get("bag_fees"))
            # fill keys added in newer versions
            for w in self.data["watches"]:
                if "outbound_after_hour" in w:  # v1.0 -> v1.1
                    h = w.pop("outbound_after_hour")
                    if w.get("outbound_hours") is None and h is not None:
                        w["outbound_hours"] = [h, 23]
                if "return_after_hour" in w:
                    h = w.pop("return_after_hour")
                    if w.get("return_hours") is None and h is not None:
                        w["return_hours"] = [h, 23]
                base = new_watch()
                for k, v in base.items():
                    w.setdefault(k, v)
            self.save()

    def save(self):
        with self._lock:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.path)

    def get(self, key, default=None):
        with self._lock:
            return self.data.get(key, default)

    def set(self, key, value):
        with self._lock:
            self.data[key] = value
            self.save()

    def watches(self) -> list[dict]:
        with self._lock:
            return copy.deepcopy(self.data["watches"])

    def upsert_watch(self, watch: dict):
        with self._lock:
            ws = self.data["watches"]
            for i, w in enumerate(ws):
                if w["id"] == watch["id"]:
                    ws[i] = watch
                    break
            else:
                ws.append(watch)
            self.save()

    def archive_past(self, today_iso: str | None = None) -> list[str]:
        """Date-specified watches: drop dates that have already departed, and move a watch whose dates
        are all over into '지난 감시' (switched off, kept with its history). Returns the archived names."""
        import datetime as _dt
        today_iso = today_iso or _dt.date.today().isoformat()
        archived = []
        with self._lock:
            changed = False
            for w in self.data["watches"]:
                if w.get("mode") != "fixed" or w.get("archived"):
                    continue
                pairs = w.get("date_pairs") or []
                live = [p for p in pairs if p and p[0] >= today_iso]
                if len(live) != len(pairs):
                    w["past_pairs"] = (w.get("past_pairs") or []) + [p for p in pairs if p not in live]
                    w["date_pairs"] = live
                    changed = True
                if pairs and not live:
                    w["archived"], w["enabled"] = True, False
                    w["archived_at"] = today_iso
                    archived.append(w["name"])
                    changed = True
            if changed:
                self.save()
        return archived

    def delete_watch(self, watch_id: str):
        with self._lock:
            self.data["watches"] = [w for w in self.data["watches"] if w["id"] != watch_id]
            self.save()
