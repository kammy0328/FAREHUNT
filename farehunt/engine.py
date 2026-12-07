"""Runs one check of a watch (or the sale pages / daily summary) and fires alerts."""
from __future__ import annotations

import datetime as dt
import html
import json
import os
import statistics
import time
import traceback
from typing import Callable

from . import airlines, alt_airports, places, baggage, chart, detector, feeds, links, notify, sale_seasons, value
from .config import calendar_donor, SKY_FIXED_EVERY_H, NEXT_DAY_SKY_RESULTS, SKY_RESULTS_PER_SEARCH, Settings
from .db import DB
from .sources import google, naver, sales, skyscanner
from .sources.base import hour_of, in_range, Offer, SourceError, passes_time_filter

SOURCE_NAMES = {"google": "구글", "skyscanner": "스카이스캐너", "naver": "네이버"}
FAULT_ID = "__fault__"
FAULT_AFTER = 3          # consecutive failures before a fault alert
FAULT_REPEAT_H = 24      # same fault re-alerted at most once a day


def fmt(p) -> str:
    return f"{p:,.0f}원" if p is not None else "-"


def today() -> dt.date:
    return dt.date.today()


WEEKDAYS = "월화수목금토일"


def dur_txt(m) -> str:
    if not m:
        return ""
    h, mm = divmod(int(m), 60)
    return f"{h}시간 {mm}분" if h and mm else (f"{h}시간" if h else f"{mm}분")


def per_person(w) -> int:
    """All sources are searched for ONE adult, so every price in the app is a per-person price
    (Naver reports per person, Google/Skyscanner the party total - searching for 1 makes them equal).
    The party check re-searches with the real head count (_search_adults) to see if seats hold."""
    return int(w.get("_search_adults", 1))


def day_txt(d: str) -> str:
    try:
        d0 = dt.date.fromisoformat(d[:10])
        return f"{d0.month}/{d0.day}({WEEKDAYS[d0.weekday()]})"
    except ValueError:
        return d[:10]


def leg_lines(label: str, leg: dict) -> list[str]:
    """✈️ 가는 편 · MM 737 피치항공
       2/7(일) 10:20 KIX → 12:20 GMP
       직항 · 2시간 · 좌석 간격 좁음 (28~29인치, 항공사 평균)"""
    flight = html.escape(leg.get("flight") or "편명 미확인")
    head = f"{label} · <b>{flight}</b> {html.escape(leg.get('airline') or '')}".rstrip()
    dep, arr = leg.get("dep", ""), leg.get("arr", "")
    plus = ""
    if dep[:10] and arr[:10] and arr[:10] != dep[:10]:
        try:
            plus = f"(+{(dt.date.fromisoformat(arr[:10]) - dt.date.fromisoformat(dep[:10])).days})"
        except ValueError:
            pass
    stops = "직항" if not leg.get("stops") else f"{leg['stops']}회 경유" + (
        f"({', '.join(v for v in leg.get('via', []) if v)})" if leg.get("via") else "")
    info = " · ".join(x for x in [stops, dur_txt(leg.get("dur_min")), airlines.pitch_text(leg)] if x)
    body = f"     {day_txt(dep)} <b>{dep[11:16]}</b> {leg.get('from', '')} → <b>{arr[11:16]}</b>{plus} {leg.get('to', '')}"
    return [head, body, f"     {info}"]


def bag_line(extra: dict, include_bag: bool) -> str:
    if not include_bag or "bag" not in extra:
        return "🧳 수하물 별도 (가격에 미포함)"
    if not extra["bag"]:
        return "🧳 위탁수하물 <b>포함 운임</b>"
    est = " 추정" if not extra.get("bag_known", True) else ""
    return f"🧳 위탁수하물 <b>추가해서 계산</b> · 운임 {fmt(extra['base'])} + 수하물{est} {fmt(extra['bag'])}"


def hours_txt(rng) -> str:
    if not rng:
        return "상관없음"
    nxt = " (다음날 새벽 포함)" if int(rng[0]) > int(rng[1]) else ""
    return f"{int(rng[0]):02d}~{int(rng[1]):02d}시{nxt}"


class Sources:
    """Thin wrapper so tests can swap in fakes."""

    def __init__(self, settings: Settings):
        self.s = settings

    def google(self, w, dep, ret):
        return google.search(self.s.get("serpapi_key"), w["origin"], w["destination"], dep, ret,
                             per_person(w), w["nonstop_only"], w.get("outbound_hours"),
                             w.get("return_hours"), self.s.get("currency"))

    def google_jp(self, w, dep, ret):
        """Same search as Japanese customers see it: Japanese point of sale, priced in yen."""
        rh = w.get("return_hours")
        if rh and int(rh[0]) > int(rh[1]):
            rh = [int(rh[0]), 23]
        return google.search(self.s.get("serpapi_key"), w["origin"], w["destination"], dep, ret,
                             per_person(w), w["nonstop_only"], w.get("outbound_hours"), rh,
                             "JPY", gl="jp", hl="ja")

    def google_booking(self, w, offer):
        return google.booking_page(self.s.get("serpapi_key"), w["origin"], w["destination"], offer.depart_date,
                                   offer.return_date, offer.extra.get("booking_token"), per_person(w),
                                   self.s.get("currency"), options=offer.extra.get("_sellers"))

    def google_sellers(self, w, offer):
        return google.booking_options(self.s.get("serpapi_key"), w["origin"], w["destination"], offer.depart_date,
                                      offer.return_date, offer.extra.get("booking_token"), per_person(w),
                                      self.s.get("currency"))

    def google_return(self, w, offer):
        rh = w.get("return_hours")
        if rh and int(rh[0]) > int(rh[1]):
            rh = [int(rh[0]), 23]
        return google.return_leg(self.s.get("serpapi_key"), w["origin"], w["destination"], offer.depart_date,
                                 offer.return_date, offer.extra.get("departure_token"), per_person(w),
                                 w["nonstop_only"], w.get("outbound_hours"), rh,
                                 self.s.get("currency"))

    def skyscanner(self, w, dep, ret, max_results=None):
        max_results = max_results or w.get("_sky_max") or SKY_RESULTS_PER_SEARCH
        return skyscanner.search(self.s.get("apify_token"), self.s.get("apify_actor"), w["origin"],
                                 w["destination"], dep, ret, per_person(w), w["nonstop_only"],
                                 self.s.get("market"), self.s.get("currency"), max_results)

    def calendar(self, w, origin, dest, start, end, monitor_name, reset):
        return skyscanner.calendar(self.s.get("apify_token"), self.s.get("apify_actor"), origin, dest,
                                   start, end, self.s.get("market"), self.s.get("currency"),
                                   monitor_name, reset)

    def naver(self, w, dep, ret):
        return naver.search(w["origin"], w["destination"], dep, ret, per_person(w))

    def sale_lines(self, url, keywords):
        return sales.fetch_sale_lines(url, keywords)

    def serp_left(self):
        key = self.s.get("serpapi_key")
        return google.account_info(key).get("total_searches_left") if key else None

    def apify_usage(self):
        tok = self.s.get("apify_token")
        return skyscanner.monthly_usage_usd(tok) if tok else None


class Engine:
    def __init__(self, settings: Settings, db: DB, sources: Sources | None = None,
                 on_event: Callable[[str, dict], None] | None = None, icon_path: str | None = None):
        self.s = settings
        self.db = db
        self.src = sources or Sources(settings)
        self.on_event = on_event or (lambda kind, data: None)
        self.icon_path = icon_path
        self.fail_counts: dict[tuple[str, str], int] = {}
        self._serp_cache: tuple[float, int | None] = (0.0, None)
        self.hot_until: dict[str, float] = {}     # watch id -> check more often until (sudden drop / sale notice)
        self.sale_hits: set[str] = set()           # watches to check right away after a related sale notice
        self._alt_cache: dict[tuple, tuple[float, dict | None]] = {}
        self._party_cache: dict[tuple, tuple[float, dict | None]] = {}
        self._sky_cache: dict[tuple, tuple[float, list]] = {}
        self._rejected: dict[tuple, list] = {}     # (watch, dep, ret) -> offers the watch's conditions excluded
        self._prog: dict[str, dict] = {}           # watch id -> {"done", "total"} while a check runs
        self._live_min: dict[str, dict] = {}       # watch id -> cheapest offer seen so far in this check     # fixed dates: Skyscanner reused for a day
        self._apify_cache: tuple[float, float | None] = (0.0, None)
        self.patrol_hits: set[str] = set()

    APIFY_BUDGET = 5.0

    def apify_spare(self) -> bool:
        """True when this month's Apify spending is comfortably below an even pace toward $5,
        so optional extra checks (more frequent calendars) can run. Unknown counts as no."""
        ts, spent = self._apify_cache
        if time.time() - ts > 6 * 3600:
            try:
                spent = self.src.apify_usage()
            except Exception:  # noqa: BLE001
                spent = None
            self._apify_cache = (time.time(), spent)
        if spent is None:
            return False
        t = dt.date.today()
        nxt = (t.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
        frac = t.day / (nxt - dt.timedelta(days=1)).day
        return spent < self.APIFY_BUDGET * frac * 0.8 and spent < self.APIFY_BUDGET * 0.85

    GOOGLE_RESERVE = 80   # extra Google searches (one-way combos, re-checks, faster checks) only above this

    def google_spare(self) -> bool:
        """True when the free Google quota has room for optional searches. Unknown counts as yes."""
        ts, left = self._serp_cache
        if time.time() - ts > 6 * 3600:
            try:
                left = self.src.serp_left()
            except Exception:  # noqa: BLE001
                left = None
            self._serp_cache = (time.time(), left)
        return left is None or left >= self.GOOGLE_RESERVE

    # ------------------------------------------------------------------ helpers
    def _log(self, wid, level, msg):
        self.db.log(wid, level, msg)
        self.on_event("log", {"watch_id": wid, "level": level, "message": msg})

    def telegram_ready(self) -> bool:
        return bool((self.s.get("telegram_token") or "").strip() and str(self.s.get("telegram_chat_id") or "").strip())

    def _send(self, text, url=None, button="예약 페이지 열기", buttons=None):
        if not self.telegram_ready():
            # never silently drop a message: make the missing setup visible on the status page and in the app
            self.db.add_source_event("telegram", False, "봇 토큰이나 Chat ID가 비어 있어서 보내지 못했어요")
            self.on_event("telegram_missing", {})
            return False
        try:
            notify.telegram_send(self.s.get("telegram_token").strip(), str(self.s.get("telegram_chat_id")).strip(),
                                 text, url, button, buttons=buttons)
            self.db.add_source_event("telegram", True)
            return True
        except Exception as e:
            self.db.log(None, "warn", f"텔레그램 전송 실패: {e}")
            self.db.add_source_event("telegram", False, str(e))
            self.on_event("telegram_failed", {"error": str(e)})
            return False

    def _urgent(self, text, url=None, button="예약 페이지 열기", buttons=None):
        """Error fare: two more Telegram pings a minute apart, and an alarm sound on the PC."""
        import threading
        for i in (1, 2):
            tm = threading.Timer(60 * i, lambda: self._send("🚨 다시 알림\n" + text, url, button, buttons))
            tm.daemon = True
            tm.start()
        if self.s.get("toast", True):
            threading.Thread(target=notify.alarm, daemon=True).start()

    def _fault(self, key: str, title: str, detail: str):
        """Something keeps failing: tell the user (at most once a day per problem)."""
        last = self.db.last_alert(FAULT_ID, key)
        if last and time.time() - last["ts"] < FAULT_REPEAT_H * 3600:
            return
        text = f"⚠️ <b>FAREHUNT 문제 알림</b>\n{html.escape(title)}\n{html.escape(detail)}"
        self.db.add_alert(FAULT_ID, key, "fault", None, title, text, None)
        self.on_event("alert", {"watch_id": FAULT_ID, "tier": "fault", "title": title, "url": None})
        self._send(text)
        if self.s.get("toast", True):
            try:
                notify.toast(f"FAREHUNT 문제: {title}", detail, None, self.icon_path)
            except Exception:
                pass

    def _track(self, w, src_key, ok, err=""):
        if src_key != "_run":
            try:
                self.db.add_source_event(src_key, ok, err)
            except Exception:  # noqa: BLE001
                pass
        k = (w["id"], src_key)
        if ok:
            self.fail_counts[k] = 0
            return
        n = self.fail_counts.get(k, 0) + 1
        self.fail_counts[k] = n
        if n == FAULT_AFTER or (n >= FAULT_AFTER and n % 10 == 0):
            name = SOURCE_NAMES.get(src_key, "감시 전체")
            self._fault(f"{w['id']}|{src_key}", f"{w['name']} · {name} {n}회 연속 실패", err[:300])

    @staticmethod
    def _enrich(offers: list[Offer]):
        """Fill missing flight numbers (Naver shows none) from other sources' identical flights,
        matched by airline + departure time + airports."""
        idx = {}
        for o in offers:
            for leg in o.extra.get("legs") or []:
                if leg.get("flight"):
                    idx[(airlines.iata(leg.get("airline", "")), leg.get("dep"), leg.get("from"))] = leg["flight"]
        for o in offers:
            for leg in o.extra.get("legs") or []:
                if not leg.get("flight"):
                    f = idx.get((airlines.iata(leg.get("airline", "")), leg.get("dep"), leg.get("from")))
                    if f:
                        leg["flight"] = f

    @staticmethod
    def alternatives(offers: list[Offer], n: int = 6) -> list[dict]:
        """Cheapest distinct itineraries across all sources, for the card's flight list."""
        out, seen = [], set()
        for o in sorted(offers, key=lambda x: x.price):
            legs = o.extra.get("legs") or []
            sig = tuple((l.get("dep"), l.get("from"), airlines.iata(l.get("airline", "")) or l.get("airline")) for l in legs) \
                or (o.source, o.price)
            if sig in seen:
                continue
            seen.add(sig)
            out.append({"source": o.source, "price": o.price, "url": o.url, "agent": o.agent,
                        "airline": o.airline, "legs": legs,
                        "base": o.extra.get("base"), "bag": o.extra.get("bag"), "bag_known": o.extra.get("bag_known"),
                        "next_day_return": o.extra.get("next_day_return", False)})
            if len(out) >= n:
                break
        return out

    def _apply_bags(self, w, offers: list[Offer]):
        if not w.get("include_bag"):
            return
        table = self.s.get("bag_fees") or baggage.DEFAULT_BAG_FEES
        legs = 2 if any(o.return_date for o in offers) else 1
        rates = self.fx_rates()
        for o in offers:
            if "base" in o.extra:
                continue
            n = 2 if o.return_date else legs
            ls = o.extra.get("legs") or []
            origins = [lg.get("from") or "" for lg in ls[:n]]
            if len(origins) < n:              # no per-leg data: outbound leaves the origin, return the destination
                origins = (origins + [w.get("origin", ""), w.get("destination", "")][len(origins):])[:n]
            fee, known = baggage.bag_total(o.extra.get("leg_airlines", []), o.airline, n, 1, table, origins, rates)
            o.extra.update(base=o.price, bag=fee, bag_known=known)
            o.price += fee

    def fx_rates(self) -> dict:
        """Won per yen / per dollar from the cached exchange rates (fx.py)."""
        out = {}
        try:
            j = float(self.s.get("fx_krw_jpy") or 0)
            u = float(self.s.get("fx_krw_usd") or 0)
            if j:
                out["JPY"] = 1 / j
            if u:
                out["USD"] = 1 / u
        except Exception:  # noqa: BLE001
            pass
        return out

    # ------------------------------------------------------------------ live progress
    def _step(self, w, text, advance=True):
        """One line of progress for the '확인 중' panel (and the progress bar)."""
        pr = self._prog.get(w["id"])
        if pr is not None and advance:
            pr["done"] = min(pr["done"] + 1, pr["total"])
        self.on_event("progress", {"watch_id": w["id"], "text": text, "ts": time.time(),
                                   "frac": (pr["done"] / pr["total"]) if pr else None})

    def _live(self, w, offers, source):
        """While a check runs: show the cheapest offer found so far, replacing it whenever a cheaper one
        turns up. Alerts are decided only at the end, on the final best."""
        if not offers or w["id"] not in self._prog:
            return
        if (w["origin"], w["destination"]) != (w.get("_o0", w["origin"]), w.get("_d0", w["destination"])):
            return                                  # alternative airports etc. are not the watch's own price
        cand = [Offer(**{**x.__dict__, "extra": dict(x.extra)}) for x in offers]
        self._apply_bags(w, cand)
        self.mark_suspects(cand)
        best = self._best(cand)
        if not best:
            return
        cur = self._live_min.get(w["id"])
        if cur is None or best.price < cur["price"]:
            legs = best.extra.get("legs") or []
            self._live_min[w["id"]] = {"price": best.price, "source": source, "agent": best.agent,
                                       "dep": best.depart_date, "ret": best.return_date,
                                       "flight": " / ".join(l.get("flight") or l.get("airline", "") for l in legs[:2])}
            self.on_event("partial", dict(self._live_min[w["id"]], watch_id=w["id"]))

    def _collect_once(self, w, dep, ret) -> tuple[list[Offer], dict, list[str]]:
        offers, insights, errors = [], {}, []
        srcs = w.get("sources", {})
        oh, rh = w.get("outbound_hours"), w.get("return_hours")
        if not w.get("_late"):
            self._rejected.pop((w["id"], dep, ret), None)
        for key in ("google", "skyscanner", "naver"):
            if not srcs.get(key):
                continue
            route = f"{dep[5:].replace('-', '/')}" + (f"~{ret[5:].replace('-', '/')}" if ret else " 편도")
            if w["origin"] != w.get("_o0", w["origin"]) or w["destination"] != w.get("_d0", w["destination"]):
                route = f"{w['origin']}→{w['destination']} " + route
            ck = (w["id"], w["origin"], w["destination"], dep, ret)
            if key == "skyscanner" and w.get("mode") == "fixed" and self.hot_until.get(w["id"], 0) < time.time():
                ts, cached = self._sky_cache.get(ck, (0, None))
                if cached is not None and time.time() - ts < SKY_FIXED_EVERY_H * 3600:
                    reuse = [Offer(**{**x.__dict__, "extra": dict(x.extra)}) for x in cached]   # reuse, saves Apify
                    if not w.get("_late"):
                        self._rejected.setdefault((w["id"], dep, ret), []).extend(
                            x for x in reuse if not passes_time_filter(x, oh, rh) or (w["nonstop_only"] and x.stops))
                    reuse = [x for x in reuse if passes_time_filter(x, oh, rh) and not (w["nonstop_only"] and x.stops)]
                    offers += reuse
                    self._step(w, f"{SOURCE_NAMES[key]} {route}: 오늘 받은 결과 재사용 ({len(reuse)}개)")
                    self._live(w, reuse, key)
                    continue
            self._step(w, f"{SOURCE_NAMES[key]} {route} 조회 중...", advance=False)
            t0 = time.time()
            try:
                if key == "google":
                    o, insights = self.src.google(w, dep, ret)
                else:
                    o = getattr(self.src, key)(w, dep, ret)
                if key == "skyscanner" and w.get("mode") == "fixed":
                    self._sky_cache[ck] = (time.time(), [Offer(**{**x.__dict__, "extra": dict(x.extra)}) for x in o])
                if not w.get("_late"):
                    self._rejected.setdefault((w["id"], dep, ret), []).extend(
                        x for x in o if not passes_time_filter(x, oh, rh) or (w["nonstop_only"] and x.stops))
                o = [x for x in o if passes_time_filter(x, oh, rh)]
                if w["nonstop_only"]:
                    o = [x for x in o if not x.stops]
                offers += o
                self._track(w, key, True)
                low = min((x.price for x in o), default=None)
                self._step(w, f"{SOURCE_NAMES[key]} {route}: 조건 맞는 {len(o)}개"
                              + (f", 최저 {fmt(low)} (수하물 전)" if low else "") + f" · {time.time() - t0:.0f}초")
                self._live(w, o, key)
            except SourceError as e:
                errors.append(f"{SOURCE_NAMES[key]}: {e}")
                self._track(w, key, False, str(e))
                self._step(w, f"{SOURCE_NAMES[key]} {route}: 실패 · {e}")
        return offers, insights, errors

    def _collect(self, w, dep, ret) -> tuple[list[Offer], dict, list[str]]:
        """All offers for one date pair. A return window that crosses midnight (e.g. 17~1시) also
        covers flights leaving just after midnight on the next day: those need a second search
        dated ret+1 (Naver, free; a small Skyscanner search only if Naver is off; Google skipped)."""
        rh = w.get("return_hours")
        if not (ret and rh and int(rh[0]) > int(rh[1])):
            offers, insights, errors = self._collect_once(w, dep, ret)
            self._enrich(offers)
            self._apply_bags(w, offers)
            self._apply_extras(w, offers)
            self.mark_suspects(offers)
            return offers, insights, errors
        same_day = dict(w, return_hours=[int(rh[0]), 23])
        offers, insights, errors = self._collect_once(same_day, dep, ret)
        nxt = (dt.date.fromisoformat(ret) + dt.timedelta(days=1)).isoformat()
        src = w.get("sources", {})
        # free Naver when it is on; Skyscanner (small search) only as a fallback
        late = dict(w, return_hours=[0, int(rh[1])], _sky_max=NEXT_DAY_SKY_RESULTS, _late=True,
                    sources={"naver": True} if src.get("naver") else {"skyscanner": bool(src.get("skyscanner"))})
        if any(late["sources"].values()):
            o2, _, e2 = self._collect_once(late, dep, nxt)
            for o in o2:
                o.extra["next_day_return"] = True
            offers += o2
            errors += [f"{e} (다음날 새벽편)" for e in e2]
        self._enrich(offers)
        self._apply_bags(w, offers)
        self._apply_extras(w, offers)
        self.mark_suspects(offers)
        return offers, insights, errors

    BAIT_RATIO = 0.85

    @classmethod
    def mark_suspects(cls, offers: list[Offer]):
        """A low-rated or not-freshly-updated seller far below everyone else often changes its price at
        checkout. Such offers stay visible but are not used as the best price."""
        trusted = [o.price for o in offers if not (o.extra.get("agent_low") or o.extra.get("agent_stale"))]
        if not trusted:
            return
        ref = min(trusted)
        for o in offers:
            if (o.extra.get("agent_low") or o.extra.get("agent_stale")) and o.price < ref * cls.BAIT_RATIO:
                o.extra["suspect"] = True

    @staticmethod
    def _best(offers: list[Offer]) -> Offer | None:
        safe = [o for o in offers if not o.extra.get("self_transfer") and not o.extra.get("suspect")] or offers
        return min(safe, key=lambda o: o.price, default=None)

    @staticmethod
    def _per_source_min(offers):
        out = {}
        for o in offers:
            if o.source not in out or o.price < out[o.source].price:
                out[o.source] = o
        return out

    @staticmethod
    def _key(w, base):
        return base + ("|bag" if w.get("include_bag") else "")

    # ------------------------------------------------------------------ alerts
    def _fire(self, w, key, verdict: detector.Verdict, best: Offer, compare: dict[str, Offer],
              extra_lines: list[str] | None = None, combo: dict | None = None, extras: dict | None = None):
        last = self.db.last_alert(w["id"], key)
        if not detector.should_alert(last, verdict.tier, best.price, now=time.time()):
            return False
        mega = verdict.tier == "mega"
        if mega and w.get("auto_open_on_mega", True):
            self._open_booking(w, best, combo)       # first, before anything else: seconds can matter
            opened_early = True
        else:
            opened_early = False
        self._complete_legs(w, best)
        sl_line = self.sellers_line(self._sellers(w, best)) if not combo else None
        head = "🔥 <b>역대급 특가</b>" if mega else "💸 <b>특가</b>"
        if verdict.flag == "error":
            head = "🚨 <b>오류 운임 의심</b> · 빨리 확인하세요" if mega else "🚨 <b>비정상 저가</b> (재확인 안 됨)"
        elif verdict.flag == "drop":
            head += " · 📉 <b>급락</b>"
        rule = "━━━━━━━━━━━━━━━"
        kind = "편도 2장" if combo else ("왕복" if best.return_date else "편도")
        if best.return_date:
            n = (dt.date.fromisoformat(best.return_date) - dt.date.fromisoformat(best.depart_date)).days
            dates = f"📅 {day_txt(best.depart_date)} → {day_txt(best.return_date)} · {n}박 {n + 1}일"
        else:
            dates = f"📅 {day_txt(best.depart_date)} 출발 (편도)"
        ex0 = extras or {}
        g = detector.price_grade(best.price, [h for h in self.db.history(w["id"], key, "best") if h["price"] != best.price
                                              or time.time() - h["ts"] > 60],
                                 self.db.all_time_min(w["id"], key, "best", before=time.time() - 60), ex0.get("expected"),
                                 verdict.flag, ex0.get("drop_prob"))
        lines = [
            f"{head} · {html.escape(w['name'])}",
            rule,
            f"💰 <b>{fmt(best.price)}</b>  {kind} · 1인"
            + (f" (성인 {w['adults']}명 총 {fmt(best.price * int(w['adults']))})" if int(w["adults"]) > 1 else ""),
            *([f"{detector.GRADE_EMOJI[g['grade']]} <b>{g['label']}</b> · {g['reason']}",
               f"<code>{detector.grade_bar(g)}</code>"] if g and g["grade"] else []),
            bag_line(best.extra, w.get("include_bag")),
            dates,
        ]
        legs = best.extra.get("legs") or []
        if combo and combo.get("conditioned") and legs:
            lines.append("")
            lines += leg_lines(f"✈️ <b>가는 편</b> {fmt(combo['out'])}", legs[0])
            if len(legs) > 1:
                lines.append("")
                lines += leg_lines(f"🛬 <b>오는 편</b> {fmt(combo['back'])}", legs[1])
            lines.append("     편도 2장을 따로 예약하는 조합이에요 (시간·수하물 조건 적용)")
        elif combo:
            lines += ["", f"✈️ <b>가는 편</b>  {fmt(combo['out'])}  ({day_txt(combo['dep'])})",
                      f"🛬 <b>오는 편</b>  {fmt(combo['back'])}  ({day_txt(combo['ret'])})",
                      "     편도 최저가 2장 합계 (시간·수하물 조건 확인 전)"]
        elif legs:
            lines.append("")
            lines += leg_lines("✈️ <b>가는 편</b>", legs[0])
            if len(legs) > 1:
                lines.append("")
                lines += leg_lines("🛬 <b>오는 편</b>", legs[1])
            elif best.return_date:
                lines.append(f"🛬 <b>오는 편</b> · {day_txt(best.return_date)} (세부 시간은 예약 페이지에서)")
        lines.append(rule)
        lines.append("📉 " + ", ".join(verdict.reasons) + (f" (평소 {fmt(verdict.baseline)})" if verdict.baseline else ""))
        seller = " · ".join(x for x in [best.agent, SOURCE_NAMES.get(best.source, "")] if x)
        if seller:
            lines.append(f"🏷 {html.escape(seller)}")
        others = [f"{SOURCE_NAMES.get(k, k)} {fmt(v.price)}" for k, v in compare.items() if v is not best]
        if others:
            lines.append("🔎 다른 사이트 · " + " · ".join(others))
        if best.extra.get("agent_rating"):
            r_ = best.extra["agent_rating"]
            lines.append(f"⭐ 판매처 평점 {r_:.1f}" + (" (낮음, 예약 전 확인 권장)" if best.extra.get("agent_low") else ""))
        ex = extras or {}
        if ex.get("signal"):
            sg = ex["signal"]
            lines.append(f"🧭 {sg['label']} · {sg['reason']}")
        if ex.get("party"):
            pt = ex["party"]
            if pt["diff"] <= 2000:
                lines.append(f"👥 {pt['n']}명이 예약해도 1인당 같은 가격 확인")
            else:
                lines.append(f"👥 {pt['n']}명 예약 시 1인당 {fmt(pt['per_person'])} (+{pt['diff']:,.0f}원)"
                             + ("" if pt["same_flight"] else " · 이 항공편은 남은 좌석 부족") + " · 특가석이 얼마 안 남았을 수 있어요")
        if ex.get("selling"):
            sl = ex["selling"]
            if sl.get("text"):
                lines.append(f"⏳ {html.escape(sl['text'])}")
            if sl.get("prev_text"):
                lines.append(f"⏳ {html.escape(sl['prev_text'])}")
        if ex.get("deadline"):
            lines.append(f"📆 {ex['deadline']['text']}")
        if ex.get("fuel"):
            lines.append(f"⛽ {ex['fuel']['text']}")
        if ex.get("relax"):
            lines.append(f"🔓 조건 완화: {html.escape(ex['relax']['text'])}")
        if best.extra.get("fees"):
            lines.append(f"🧾 결제 단계 추가 비용 포함: {html.escape(best.extra['fees_txt'])}")
        if ex.get("drop_prob"):
            lines.append(f"🎲 {ex['drop_prob']['text']} ({ex['drop_prob']['basis']})")
        if ex.get("alt"):
            al = ex["alt"]
            lines.append(f"🛫 대체 공항 {al['name']}({al['code']}) {al['side']}이면 {fmt(al['total'])} "
                         f"(이동비 약 {fmt(al['ground'])} 포함) · {fmt(al['save'])} 저렴")
        if ex.get("weekday"):
            lines.append(f"📊 {ex['weekday']['text']}")
        if ex.get("nearby"):
            nb = ex["nearby"]
            lines.append(f"📆 주변 날짜 {day_txt(nb['dep'])} → {day_txt(nb['ret'])} 이면 약 {fmt(nb['save'])} 더 저렴 (편도 최저가 기준)")
        if ex.get("value_pick"):
            vp = ex["value_pick"]
            fl = " / ".join(l.get("flight") or l.get("airline", "") for l in vp.get("legs") or [])
            lines.append(f"💡 가성비 추천 {html.escape(fl)} {fmt(vp['price'])} (+{vp['extra_cost']:,.0f}원 · {', '.join(vp['why'])})")
        if sl_line:
            lines.append(sl_line)
        lines += extra_lines or []
        text = "\n".join(lines)
        title = f"{'역대급 특가' if mega else '특가'} {fmt(best.price)} · {w['name']}"
        plain = f"{w['origin']}→{w['destination']} {best.depart_date}~{best.return_date}\n" + ", ".join(verdict.reasons)

        lk = links.all_links(w["origin"], w["destination"], best.depart_date, best.return_date, w["adults"])
        buttons = [[("🛒 예약하기", best.url or lk["스카이스캐너"])]]
        if combo:
            buttons = [[("🛒 가는 편 예약", combo.get("out_url") or lk["스카이스캐너"]),
                        ("🛒 오는 편 예약", combo.get("back_url") or lk["스카이스캐너"])]]

        legs0 = (best.extra.get("legs") or [{}])[0]
        airline = (legs0.get("airline") or best.airline or "").split(",")[0].strip()
        hour = hour_of(legs0.get("dep") or best.depart_time)
        aid = self.db.add_alert(w["id"], key, verdict.tier, best.price, title, text, best.url)
        self.db.add_alert_meta(aid, w["id"], airline, hour, verdict.tier)
        self.on_event("alert", {"watch_id": w["id"], "tier": verdict.tier, "title": title, "url": best.url})
        self._send(text, buttons=buttons)
        if verdict.flag == "error" and mega:
            self._urgent(text, buttons=buttons)
        if self.s.get("toast", True):
            try:
                notify.toast(title, plain, best.url, self.icon_path)
            except Exception:
                pass
        if mega and not opened_early and w.get("auto_open_on_mega", True) and best.url:
            notify.open_url(best.url)
        return True

    # ------------------------------------------------------------------ what a looser condition would save
    RELAX_MIN_WON, RELAX_MIN_PCT = 15000, 0.07

    def _relax(self, w, dep, ret, best: Offer) -> dict | None:
        """Among the flights the watch's own conditions excluded (time windows, nonstop only), is one
        much cheaper? Costs nothing: uses the results already fetched for this check."""
        rej = self._rejected.get((w["id"], dep, ret)) or []
        if not rej or not best:
            return None
        rej = [Offer(**{**x.__dict__, "extra": dict(x.extra)}) for x in rej
               if not x.extra.get("self_transfer")]
        self._enrich(rej)
        self._apply_bags(w, rej)
        self.mark_suspects(rej)
        rej = [x for x in rej if not x.extra.get("suspect")]
        if not rej:
            return None
        oh, rh = w.get("outbound_hours"), w.get("return_hours")
        need = max(self.RELAX_MIN_WON, best.price * self.RELAX_MIN_PCT)
        o = min(rej, key=lambda x: x.price)
        save = best.price - o.price
        if save < need:
            return None
        why = []
        h1, h2 = hour_of(o.depart_time), hour_of(o.return_time) if o.return_date else None
        if h1 is not None and not in_range(h1, oh):
            why.append(f"가는 편을 {h1}시대 출발까지 넓히면")
        if h2 is not None and not in_range(h2, rh):
            why.append(f"오는 편을 {h2}시대 출발까지 넓히면")
        if w.get("nonstop_only") and o.stops:
            why.append(f"경유 {o.stops}회를 허용하면")
        if not why:
            return None
        legs = o.extra.get("legs") or []
        fl = " / ".join((l.get("flight") or l.get("airline") or "") for l in legs) or o.airline
        return {"save": save, "price": o.price, "url": o.url, "flight": fl, "source": o.source,
                "text": " · ".join(why) + f" {fmt(o.price)} ({save:,.0f}원 저렴)" + (f" · {fl}" if fl else "")}

    # ------------------------------------------------------------------ extra costs at checkout
    def _apply_extras(self, w, offers: list[Offer]):
        """Fees that only show up at checkout (agency booking fee, seat selection ...) from the table in
        Settings: added to the price so sellers are compared by what is really paid."""
        table = self.s.get("extra_fees") or []
        if not table:
            return
        for o in offers:
            if "fees" in o.extra:
                continue
            total, parts = 0, []
            legs = 2 if o.return_date else 1
            names = [n for n in (o.extra.get("leg_airlines") or []) if n] or [(o.airline or "").split(",")[0].strip()]
            for row in table:
                key = row["name"].lower()
                if row.get("per") == "leg":       # airline fee per flight (seat selection etc.)
                    n = sum(1 for a in (names + names[:1] * legs)[:legs] if a and (key in a.lower() or a.lower() in key))
                elif row.get("per") == "all":     # e.g. card fee on every booking
                    n = 1
                else:                             # per booking, matched on the seller's name
                    n = 1 if key and key in (o.agent or "").lower() else 0
                if n:
                    total += int(row["fee"]) * n
                    parts.append(f"{row['name']} {int(row['fee']) * n:,}원")
            if total:
                o.extra["fees"] = total
                o.extra["fees_txt"] = ", ".join(parts)
                o.price += total

    # ------------------------------------------------------------------ fuel surcharge
    def check_fuel(self) -> str:
        """Once a day from the 10th: has next month's fuel surcharge been announced?"""
        from . import fuel
        t = today()
        nm = fuel.next_month(t)
        info = self.s.get("fuel_info") or {}
        if info.get("manual"):
            return "유류할증료: 직접 입력한 값 사용"
        if info.get("month") == nm.strftime("%Y-%m"):
            return "유류할증료: 다음 달 공지 확인됨"
        if t.day < 10:
            return "유류할증료: 다음 달 공지 전"
        if time.time() < float(self.s.get("fuel_blocked_until") or 0):
            return "유류할증료: 공지 페이지가 자동 접속을 막아서 쉬는 중 (설정에서 직접 입력할 수 있어요)"
        try:
            got = fuel.fetch(nm)
        except fuel.Unavailable as e:
            self.db.add_source_event("fuel", str(e) == "아직 공지 전", str(e))
            if "HTTP 403" in str(e) or "HTTP 429" in str(e):      # the site refuses automated visits: back off
                self.s.set("fuel_blocked_until", time.time() + 7 * 86400)
            return f"유류할증료: {e}"
        info = {"month": nm.strftime("%Y-%m"), "url": fuel.notice_url(nm), "ts": time.time(),
                **{k: list(v) for k, v in got.items()}}
        self.s.set("fuel_info", info)
        self.db.add_source_event("fuel", True)
        lines = []
        for w in self.s.watches():
            if not w.get("enabled") or w.get("archived") or baggage.in_japan(w["origin"]):
                continue
            adv = fuel.advice(info, w["destination"], True, t)
            if adv:
                lines.append(f"• {html.escape(w['name'])}: {adv['text']}")
        if lines:
            self._send("⛽ <b>다음 달 유류할증료 공지</b>\n" + "\n".join(lines), url=info["url"], button="공지 보기")
        self.on_event("fuel", {})
        return "유류할증료: 다음 달 공지 반영" + (f" ({len(lines)}개 감시에 알림)" if lines else "")

    def _fuel(self, w, ret) -> dict | None:
        if baggage.in_japan(w.get("_o0") or w["origin"]):
            return None                # tickets starting in Japan are priced in yen on a 2-month cycle
        try:
            from . import fuel
            return fuel.advice(self.s.get("fuel_info"), w.get("_d0") or w["destination"], bool(ret), today())
        except Exception:  # noqa: BLE001
            return None

    # ------------------------------------------------------------------ buy-by date / fare buckets
    @staticmethod
    def flight_sig(o: Offer) -> str | None:
        legs = o.extra.get("legs") or []
        fl = []
        for l in legs:                       # flight number, or airline + departure time (Naver has no numbers)
            f = str(l.get("flight") or "").split(",")[0].replace(" ", "")
            if not f:
                a = str(l.get("airline") or "").split(",")[0].strip()
                d_ = str(l.get("dep") or "")
                t_ = d_[11:16] if len(d_) >= 16 else d_[:5]
                f = f"{a} {t_}" if a and t_ else ""
            fl.append(f)
        if not legs or not all(fl):
            return None
        return "/".join(fl) + f"@{o.depart_date}" + (f"~{o.return_date}" if o.return_date else "")

    def _record_flights(self, w, key, offers: list[Offer]):
        per: dict[str, float] = {}
        for o in offers:
            sig = self.flight_sig(o)
            if sig and (sig not in per or o.price < per[sig]):
                per[sig] = o.price
        rows = sorted(per.items(), key=lambda kv: kv[1])[:20]
        if rows:
            try:
                self.db.add_flight_prices(w["id"], key, rows)
            except Exception:  # noqa: BLE001
                pass

    def _selling(self, w, key, best: Offer, prev_detail: dict | None) -> dict | None:
        """Is the cheap fare on this flight running out? (the same flight stepping up in price)"""
        out = {}
        sig = self.flight_sig(best)
        name = lambda sg: sg.split("@")[0].replace("/", " · ")  # noqa: E731
        if sig:
            st = detector.bucket_steps(self.db.flight_series(w["id"], key, sig))
            if st:
                days = max(1, round((time.time() - st["last_ts"]) / 86400))
                out.update(steps=st["steps"], added=st["added"], flight=name(sig),
                           text=f"{name(sig)} 특가석이 최근 2주 동안 {st['steps']}번 빠지며 {st['added']:,.0f}원 올랐어요"
                                + (" · 남은 특가석이 적을 수 있어요" if st["steps"] >= 2 or days <= 3 else ""))
        if prev_detail:
            try:
                prev = Offer(**{k: prev_detail[k] for k in ("source", "price", "depart_date", "return_date")},
                             extra=prev_detail.get("extra") or {})
                psig = self.flight_sig(prev)
            except Exception:  # noqa: BLE001
                psig = None
            if psig and psig != sig:
                ps = self.db.flight_series(w["id"], key, psig, days=4)
                if len(ps) >= 2 and ps[-1][1] - ps[-2][1] >= max(detector.STEP_WON, ps[-2][1] * detector.STEP_PCT):
                    out["prev_text"] = (f"지난번 최저가였던 {name(psig)}는 특가석이 빠져 "
                                        f"{ps[-1][1] - ps[-2][1]:,.0f}원 올랐어요")
        return out or None

    def rise_curve(self) -> dict:
        ts, curve = getattr(self, "_curve_cache", (0, None))
        if curve is None or time.time() - ts > 6 * 3600:
            try:
                curve = detector.rise_curve(self.db.curve_rows())
            except Exception:  # noqa: BLE001
                curve = {}
            self._curve_cache = (time.time(), curve)
        return curve

    @staticmethod
    def is_peak(dep, ret=None) -> bool:
        try:
            from . import holidays_kr_jp
            if holidays_kr_jp.near_trip(dep, ret or None):
                return True
        except Exception:  # noqa: BLE001
            pass
        d = dt.date.fromisoformat(dep)
        return (d.month == 12 and d.day >= 20) or (d.month == 1 and d.day <= 3) \
            or (d.month == 7 and d.day >= 20) or (d.month == 8 and d.day <= 20)

    def _deadline(self, dep, ret=None) -> dict | None:
        return detector.buy_deadline(self.rise_curve(), dep, today(), self.is_peak(dep, ret))

    def _deadline_remind(self, w, key, dl: dict | None, best: Offer, grade: dict | None):
        """Telegram nudge 3 days before, the day before and on the buy-by date (once each)."""
        if not dl or dl["days_until"] not in (3, 1, 0):
            return
        sent = {k: v for k, v in (self.s.get("deadline_sent") or {}).items() if time.time() - v < 30 * 86400}
        sig = f"{w['id']}|{key}|{dl['date']}|{dl['days_until']}"
        if sig in sent:
            return
        when = "오늘" if dl["days_until"] == 0 else ("내일" if dl["days_until"] == 1 else f"{dl['days_until']}일 뒤")
        g = f" · 판정 {grade['label']}" if grade and grade.get("label") else ""
        dates = day_txt(best.depart_date) + (f" → {day_txt(best.return_date)}" if best.return_date else " 편도")
        body = "\n".join([
            f"⏰ <b>구매 마지노선 {when}</b> · {html.escape(w['name'])}",
            f"📅 {dates}",
            f"💰 지금 최저 <b>{fmt(best.price)}</b>{g}",
            f"📈 {dl['text']}",
        ])
        lk = links.all_links(w["origin"], w["destination"], best.depart_date, best.return_date, w["adults"])
        if self._send(body, buttons=[[("🛒 예약하기", best.url or lk["스카이스캐너"])]]) is not False:
            sent[sig] = time.time()
            self.s.set("deadline_sent", sent)

    def _sellers(self, w, best: Offer) -> dict | None:
        """Airline's own site vs travel agencies for this exact itinerary (Google results only; one extra
        Google search, only when an alert is going out)."""
        if "_sellers_sum" in best.extra:
            return best.extra["_sellers_sum"]
        best.extra["_sellers_sum"] = None
        fn = getattr(self.src, "google_sellers", None)
        if best.source != "google" or not best.extra.get("booking_token") or not fn:
            return None
        try:
            opts = fn(w, best) or []
        except Exception as e:  # noqa: BLE001
            self.db.log(w["id"], "warn", f"판매처 비교 실패: {e}")
            return None
        best.extra["_sellers"] = opts
        priced = [o for o in opts if o.get("price")]
        if not priced:
            return None
        air = next((o for o in priced if o["airline"]), None)
        ota = next((o for o in priced if not o["airline"]), None)
        sm = {"airline": air and {"name": air["name"], "price": air["price"]},
              "ota": ota and {"name": ota["name"], "price": ota["price"]},
              "n": len(priced)}
        best.extra["_sellers_sum"] = sm
        return sm

    @staticmethod
    def sellers_line(sm: dict | None) -> str | None:
        if not sm:
            return None
        a, o = sm.get("airline"), sm.get("ota")
        if a and o:
            d = a["price"] - o["price"]
            tail = (f" → 여행사가 {d:,.0f}원 쌈 (변경·환불 조건 확인)" if d >= 1000
                    else f" → 항공사 직판이 {-d:,.0f}원 쌈" if d <= -1000 else " → 거의 같아요, 직판 추천")
            return (f"🏷 판매처 비교 (운임만, 1인): {html.escape(a['name'])} 직판 {fmt(a['price'])} · "
                    f"{html.escape(o['name'])} {fmt(o['price'])}{tail}")
        if a:
            return f"🏷 {html.escape(a['name'])} 직판 {fmt(a['price'])} (다른 판매처 없음)"
        return f"🏷 항공사 직판 없음 · 최저 판매처 {html.escape(o['name'])} {fmt(o['price'])}"

    def _open_booking(self, w, best: Offer, combo: dict | None = None):
        """역대급: open the booking page in the browser right away. Google results go one step further,
        to the seller's own page with these flights already selected; one-way combos open both tickets."""
        if combo and (combo.get("out_url") or combo.get("back_url")):
            for u in (combo.get("out_url"), combo.get("back_url")):
                if u:
                    notify.open_url(u)
            return
        url = best.url
        try:
            if best.source == "google":
                self._complete_legs(w, best)          # round trips: the return leg carries the booking token
                self._sellers(w, best)
                fn = getattr(self.src, "google_booking", None)
                if fn and best.extra.get("booking_token"):
                    page = fn(w, best)
                    if page:
                        url = google.booking_launcher(page, os.path.dirname(os.path.abspath(getattr(self.db, "path", "."))))
                        best.extra["booking_with"] = page.get("name")
        except Exception as e:  # noqa: BLE001 - fall back to the search page
            self.db.log(w["id"], "warn", f"예약 페이지 바로 열기 실패, 검색 페이지로 열어요: {e}")
        if url:
            notify.open_url(url)
            self._log(w["id"], "ok", "역대급 특가: 예약 페이지를 자동으로 열었어요"
                      + (f" ({best.extra['booking_with']})" if best.extra.get("booking_with") else ""))

    def _complete_legs(self, w, best: Offer):
        """Google's first search only describes the outbound flight; fetch the return for the alert."""
        legs = best.extra.get("legs") or []
        if best.source != "google" or not best.return_date or len(legs) != 1 or not best.extra.get("departure_token"):
            return
        fn = getattr(self.src, "google_return", None)
        if not fn:
            return
        try:
            back = fn(w, best)
        except Exception as e:
            self.db.log(w["id"], "warn", f"구글 귀국편 세부 조회 실패: {e}")
            return
        if not back:
            return
        back = dict(back)
        tok = back.pop("_booking_token", None)
        if tok:
            best.extra["booking_token"] = tok
        legs.append(back)
        best.extra["legs"] = legs
        if back.get("airline"):
            best.extra["leg_airlines"] = [legs[0].get("airline", "").split(",")[0].strip(),
                                          back["airline"].split(",")[0].strip()]
            if w.get("include_bag") and "base" in best.extra:
                fee, known = baggage.bag_total(best.extra["leg_airlines"], best.airline, 2, 1,
                                               self.s.get("bag_fees") or baggage.DEFAULT_BAG_FEES,
                                               [w.get("origin", ""), w.get("destination", "")], self.fx_rates())
                best.extra.update(bag=fee, bag_known=known)
                best.price = best.extra["base"] + fee

    # ------------------------------------------------------------------ modes
    def _check_fixed(self, w) -> str:
        t = today().isoformat()
        summaries = []
        pairs = [p for p in w.get("date_pairs", []) if p and p[0] and p[0] > t]
        if not pairs:
            return "확인할 날짜가 없어요 (모두 지났거나 비어 있음)"
        nearby = self._nearby_dates(w, [(p[0], p[1] if len(p) > 1 else "") for p in pairs])
        for dep, ret in ((p[0], p[1] if len(p) > 1 else "") for p in pairs):
            key = self._key(w, f"{dep}|{ret}")
            offers, insights, errors = self._collect(w, dep, ret)
            for e in errors:
                self._log(w["id"], "warn", f"{dep}~{ret} {e}")
            per = self._per_source_min(offers)
            for src, o in per.items():
                self.db.add_obs(w["id"], key, src, o.price, o.depart_date, o.return_date, o.url)
            best = self._best(offers)
            # round trips: also price two separate one-way tickets with the same conditions
            oc = self._one_way_combo(w, dep, ret, hot=time.time() < self.hot_until.get(w["id"], 0)) if ret else None
            if oc:
                self.db.add_obs(w["id"], key, "combo", oc["price"], dep, oc["ret"], oc["out_url"], oc)
                self._step(w, f"{dep[5:]}~{ret[5:]}: 편도 2장 {fmt(oc['price'])}")
            if not best:
                summaries.append(f"{dep}~{ret or '편도'}: 조건에 맞는 {'왕복' if oc else '항공편'} 없음"
                                 + (f" · 편도 2장 {fmt(oc['price'])}" if oc else ""))
                continue
            self._record_flights(w, key, offers)
            prev_row = self.db.latest_best_key(w["id"], key) if hasattr(self.db, "latest_best_key") else None
            hist = self.db.history(w["id"], key, "best")
            hist60 = self.db.history(w["id"], key, "best", days=60)
            allmin = self.db.all_time_min(w["id"], key, "best")
            ins = insights if not w.get("include_bag") else None  # Google's price level is bag-less
            days_left = (dt.date.fromisoformat(dep) - today()).days
            expected = detector.expected_by_days_left(hist60, dep, days_left)
            gp = self._google_prior(insights, best)
            v = detector.evaluate(best.price, hist, allmin, self.deal_pct(w), w["mega_pct"],
                                  w.get("target_price") or 0, ins, expected=expected, days_left=days_left,
                                  prior=(gp or {}).get("history"))
            an = detector.anomaly(best.price, hist, detector.daily_baseline(hist), allmin)
            detector.apply_anomaly(v, an)
            if an:
                self.hot_until[w["id"]] = time.time() + 12 * 3600
            detail = best.to_dict()
            detail["alts"] = self.alternatives(offers)
            detail["value_pick"] = self._value_pick(offers)
            daily = chart.daily_min(hist + [{"price": best.price, "ts": time.time()}])
            detail["signal"] = detector.buy_signal(daily, best.price, days_left)
            detail["nearby"] = nearby.get((dep, ret)) if nearby else None
            detail["expected"] = expected
            detail["flag"] = v.flag
            detail["drop_prob"] = detector.drop_probability(self.db.obs_with_depart(w["id"]), best.price, days_left, daily)
            detail["weekday"] = self._weekday(w)
            detail["deadline"] = self._deadline(dep, ret)
            detail["relax"] = self._relax(w, dep, ret, best)
            detail["fuel"] = self._fuel(w, ret)
            try:
                prev_d = json.loads(prev_row["detail"]) if prev_row and prev_row.get("detail") else None
            except ValueError:
                prev_d = None
            detail["selling"] = self._selling(w, key, best, prev_d)
            if ret:
                detail["alt"] = self._alt_airport(w, dep, ret, best.price)
            if v.tier == "mega":
                self._confirm_mega(w, v, best, per, dep, ret)
                detail["flag"] = v.flag
            detail["gprior"] = gp
            sus = [o for o in offers if o.extra.get("suspect")]
            if sus:
                cheap = min(sus, key=lambda o: o.price)
                detail["suspect"] = {"price": cheap.price, "agent": cheap.agent, "rating": cheap.extra.get("agent_rating")}
            detail["grade"] = self._grade_now(w, key, best.price, detail)
            self._deadline_remind(w, key, detail.get("deadline"), best, detail["grade"])
            gl = (detail["grade"] or {}).get("label", "판단 중")
            self._step(w, f"{dep[5:]}~{(ret or '')[5:]}: 최저 {fmt(best.price)} ({best.source}) · 판정 {gl}"
                          + (f" · {'역대급' if v.tier == 'mega' else '특가'} 알림 대상" if v.tier else ""))
            good = v.tier or (detail["grade"] and detail["grade"]["grade"] >= 4)
            if good and best.source != "naver_party":
                detail["party"] = self._party_check(w, best, dep, ret, force=bool(v.tier))
            self.db.add_obs(w["id"], key, "best", best.price, best.depart_date, best.return_date, best.url, detail)
            extra_l = []
            if oc and oc["price"] < best.price:
                extra_l.append(f"🧩 편도 2장으로 따로 사면 {fmt(oc['price'])} (왕복보다 {best.price - oc['price']:,.0f}원 저렴)")
            fired = self._fire(w, key, v, best, per, extra_l or None, extras=detail) if v.tier else False
            tag = f" [{detector.TIER_LABEL[v.tier]}{' 알림' if fired else ''}]" if v.tier else ""
            nd = f" (귀국 {best.return_date[5:]} {best.return_time[11:16]}, 다음날 새벽)" if best.extra.get('next_day_return') else ""
            summaries.append(f"{dep}~{ret or '편도'}: {fmt(best.price)} ({SOURCE_NAMES.get(best.source, best.source)}){nd}{tag}"
                             + (f" · 편도 2장 {fmt(oc['price'])}" if oc else ""))
        return " | ".join(summaries)

    def _check_flex(self, w) -> str:
        start = today() + dt.timedelta(days=1)
        end = today() + dt.timedelta(days=int(w["flex_days_ahead"]))
        tmin, tmax = int(w["flex_trip_min"]), int(w["flex_trip_max"])
        if not w.get("sources", {}).get("skyscanner"):
            return "상시 감시는 스카이스캐너 소스가 켜져 있어야 해요"
        reset = not self.db.calendar(w["id"], "out")
        try:
            for direction, o, d in (("out", w["origin"], w["destination"]), ("back", w["destination"], w["origin"])):
                back_end = end + dt.timedelta(days=tmax) if direction == "back" else end
                rows = self.src.calendar(w, o, d, start.isoformat(), back_end.isoformat(),
                                         f"fh-{w['id']}-{direction}", reset)
                for r in rows:
                    self.db.upsert_calendar(w["id"], direction, r["date"], r["price"], r.get("url"))
            self._track(w, "skyscanner", True)
        except SourceError as e:
            self._track(w, "skyscanner", False, str(e))
            raise
        out = {k: v for k, v in self.db.calendar(w["id"], "out").items() if start.isoformat() <= k <= end.isoformat()}
        back = self.db.calendar(w["id"], "back")
        combos = []
        for d, orow in out.items():
            dd = dt.date.fromisoformat(d)
            for k in range(tmin, tmax + 1):
                r = (dd + dt.timedelta(days=k)).isoformat()
                if r in back:
                    combos.append((orow["price"] + back[r]["price"], d, r))
        if not combos:
            return "캘린더 가격을 아직 못 받았어요"
        combos.sort()
        per_day_best = {}
        for total, d, r in combos:
            per_day_best.setdefault(d, (total, r))
        total, d, r = combos[0]
        # trips touching a public holiday are always dearer: compare like with like
        from . import holidays_kr_jp
        is_hol = {dd: bool(holidays_kr_jp.near_trip(dd, rr, margin=0)) for dd, (_, rr) in per_day_best.items()}
        same = [t for dd, (t, _) in per_day_best.items() if is_hol[dd] == is_hol.get(d, False)]
        window_med = statistics.median(same if len(same) >= 5 else [t for t, _ in per_day_best.values()])
        key = self._key(w, "flex")
        # calendar fares are bag-less one-ways; trend tracking uses them as-is (same basis every day)
        hist = self.db.history(w["id"], key, "calendar")
        allmin = self.db.all_time_min(w["id"], key, "calendar")
        v = detector.evaluate(total, hist, allmin, self.deal_pct(w), w["mega_pct"],
                              0, None, window_baseline=window_med)
        # one date far below the rest of the window (or a sudden fall) -> check it properly right away
        an = detector.anomaly(total, hist, window_med, allmin)
        detector.apply_anomaly(v, an)
        if an:
            self.hot_until[w["id"]] = time.time() + 12 * 3600
        rt_url = links.skyscanner(w["origin"], w["destination"], d, r, w["adults"])
        self.db.add_obs(w["id"], key, "calendar", total, d, r, rt_url,
                        {"out": out[d]["price"], "back": back[r]["price"],
                         "out_url": out[d].get("url"), "back_url": back[r].get("url")})
        summary = f"편도 조합 후보 {d}~{r} {fmt(total)} (기간 중앙값 {fmt(window_med)})"
        target = w.get("target_price") or 0
        hot = bool(v.tier or target)

        # Round-trip check for the cheapest date pair, with time windows / nonstop / bags applied.
        # Every run: Naver only (free). When it looks like a deal: every enabled source.
        if hot:
            offers, insights, errors = self._collect(w, d, r)
        elif w.get("sources", {}).get("naver"):
            offers, insights, errors = self._collect(dict(w, sources={"naver": True}), d, r)
        else:
            offers, insights, errors = [], {}, []
        for e in errors:
            self._log(w["id"], "warn", f"왕복 확인 {e}")
        per = self._per_source_min(offers)
        rt = self._best(offers)
        if rt:
            fkey = f"{key}|{rt.depart_date}|{rt.return_date}"
            self._record_flights(w, fkey, offers)
            prev_row = self.db.latest_best_key(w["id"], key)
            detail = rt.to_dict()
            detail["alts"] = self.alternatives(offers)
            detail["value_pick"] = self._value_pick(offers)
            rt_hist = self.db.history(w["id"], key, "best")
            if len({int(h["ts"] // 86400) for h in rt_hist}) < 3:
                # no record yet: the usual price is the window's typical trip (one-way calendar sums) + bags
                detail["expected"] = window_med + (rt.extra.get("bag") or 0)
            daily = chart.daily_min(rt_hist + [{"price": rt.price, "ts": time.time()}])
            dl = (dt.date.fromisoformat(rt.depart_date) - today()).days if rt.depart_date else None
            detail["signal"] = detector.buy_signal(daily, rt.price, None)
            detail["drop_prob"] = detector.drop_probability(self.db.obs_with_depart(w["id"]), rt.price, dl, daily)
            detail["weekday"] = self._weekday(w)
            if rt.depart_date:
                detail["deadline"] = self._deadline(rt.depart_date, rt.return_date)
                detail["relax"] = self._relax(w, d, r, rt)
                detail["fuel"] = self._fuel(w, rt.return_date)
            try:
                prev_d = json.loads(prev_row["detail"]) if prev_row and prev_row.get("detail") else None
            except ValueError:
                prev_d = None
            if prev_d and (prev_d.get("depart_date"), prev_d.get("return_date")) != (rt.depart_date, rt.return_date):
                prev_d = None                    # a different date pair: nothing to compare per flight
            detail["selling"] = self._selling(w, fkey, rt, prev_d)
            rt_an = detector.anomaly(rt.price, rt_hist, detector.daily_baseline(rt_hist),
                                     self.db.all_time_min(w["id"], key, "best"))
            if rt_an and (not v.flag or rt_an["kind"] == "error"):
                detector.apply_anomaly(v, rt_an)
                hot = True
            detail["flag"] = v.flag
            if rt.return_date:
                detail["alt"] = self._alt_airport(w, rt.depart_date, rt.return_date, rt.price)
            detail["grade"] = self._grade_now(w, key, rt.price, detail)
            if v.tier or (detail["grade"] and detail["grade"]["grade"] >= 4):
                detail["party"] = self._party_check(w, rt, rt.depart_date, rt.return_date, force=bool(v.tier))
            self.db.add_obs(w["id"], key, "best", rt.price, rt.depart_date, rt.return_date, rt.url, detail)
            summary += f" · 왕복 확인 {fmt(rt.price)} ({SOURCE_NAMES.get(rt.source, rt.source)})"
        elif offers == [] and not errors and (hot or w.get("sources", {}).get("naver")):
            summary += " · 조건에 맞는 왕복 없음"

        # Two one-way tickets for the same dates, with the same conditions (time windows, nonstop, bags).
        oc = self._one_way_combo(w, d, r, hot)
        if oc:
            self.db.add_obs(w["id"], key, "combo", oc["price"], d, oc["ret"], oc["out_url"], oc)
            summary += f" · 편도 2장 {fmt(oc['price'])}"
        if not hot:
            return summary

        extra = []
        combo = None
        if oc and (not rt or oc["price"] < rt.price):
            o_, b_ = oc["out"], oc["back"]
            best = Offer(source="naver", price=oc["price"], depart_date=d, return_date=oc["ret"], url=oc["out_url"],
                         agent="편도 2장 조합", airline=" / ".join(dict.fromkeys([o_["airline"], b_["airline"]])),
                         extra={"legs": (o_["extra"].get("legs") or [])[:1] + (b_["extra"].get("legs") or [])[:1]})
            if w.get("include_bag"):
                best.extra.update(base=o_["extra"].get("base", o_["price"]) + b_["extra"].get("base", b_["price"]),
                                  bag=o_["extra"].get("bag", 0) + b_["extra"].get("bag", 0),
                                  bag_known=o_["extra"].get("bag_known", True) and b_["extra"].get("bag_known", True))
            combo = {"conditioned": True, "dep": d, "ret": oc["ret"], "out": o_["price"], "back": b_["price"],
                     "out_url": oc["out_url"], "back_url": oc["back_url"]}
            if rt:
                extra.append(f"🔁 같은 날짜 왕복 최저가는 {fmt(rt.price)}")
        elif rt:
            best = rt
            if oc:
                extra.append(f"🗓 같은 조건 편도 2장은 {fmt(oc['price'])}")
        else:
            combo = {"dep": d, "ret": r, "out": out[d]["price"], "back": back[r]["price"],
                     "out_url": out[d].get("url"), "back_url": back[r].get("url")}
            best = Offer(source="skyscanner", price=total, depart_date=d, return_date=r,
                         url=rt_url, agent="편도 2장 조합 (왕복 검색 링크)")
            if w.get("include_bag"):
                best.extra.update(base=total, bag=baggage.UNKNOWN_FEE * 2, bag_known=False)
                best.price = total + best.extra["bag"]
            extra.append(f"가는 편 {hours_txt(w.get('outbound_hours'))} · 오는 편 {hours_txt(w.get('return_hours'))} 조건에 맞는 왕복은 못 찾았어요")
        if target and best.price <= target:
            v.tier = "mega"
            v.reasons.insert(0, f"목표가 {target:,.0f}원 이하")
        if not v.tier:
            return summary
        # the baseline is on one-way calendar sums, not on the confirmed (bag-inclusive) round-trip price
        v.reasons = [f"편도 최저가 조합이 {x}" if "중앙값" in x else x for x in v.reasons]
        v.baseline = None
        if v.tier == "mega" and best is rt:
            self._confirm_mega(w, v, best, per, d, r)
        fx = None
        if best is rt and rt is not None:
            row = self.db.latest_best_key(w["id"], key)
            try:
                fx = {k: v_ for k, v_ in json.loads(row["detail"]).items() if k in ("selling", "deadline", "relax", "fuel")} if row else None
            except (ValueError, TypeError):
                fx = None
        fired = self._fire(w, key, v, best, per, extra, combo, extras=fx)
        return summary + f" [{detector.TIER_LABEL[v.tier]}{' 알림' if fired else ''}]"

    def _weekday(self, w) -> dict | None:
        """Cheapest departure weekday from this watch's (or a same-route always-on watch's) calendars."""
        src = w if w["mode"] == "flex" else calendar_donor(w, self.s.watches())
        if not src:
            return None
        same = src["origin"] == w["origin"]
        out = self.db.calendar(src["id"], "out" if same else "back")
        back = self.db.calendar(src["id"], "back" if same else "out")
        po, pb = detector.weekday_pattern(out), detector.weekday_pattern(back)
        txt = detector.weekday_text(po, pb)
        return {"text": txt, "out": po, "back": pb} if txt else None

    def _alt_airport(self, w, dep, ret, ref_price) -> dict | None:
        """Same dates from a nearby alternative airport (Naver, free), ground transfer cost included.
        Checked at most once a day per date pair."""
        if w.get("alt_airports", True) and w.get("sources", {}).get("naver"):
            self._step(w, "대체 공항 비교 (하루 한 번)", advance=False)
        if not w.get("alt_airports", True) or not w.get("sources", {}).get("naver"):
            return None
        best = None
        for o2, d2, alt in alt_airports.combos(w["origin"], w["destination"]):
            ck = (w["id"], dep, ret, o2, d2)
            ts, cached = self._alt_cache.get(ck, (0, None))
            if time.time() - ts < 24 * 3600:
                res = cached
            else:
                res = None
                try:
                    offers, _, errors = self._collect(dict(w, origin=o2, destination=d2, sources={"naver": True}), dep, ret)
                    o = self._best(offers)
                    if o:
                        ground = alt["ground"] * int(w["adults"]) * 2
                        res = {"code": alt["code"], "name": alt["name"], "side": "출발" if o2 != w["origin"] else "도착",
                               "price": o.price, "ground": ground, "total": o.price + ground, "note": alt["note"],
                               "url": o.url, "airline": o.airline, "legs": o.extra.get("legs") or []}
                    else:
                        self._log(w["id"], "ok", f"대체 공항 {alt['name']}({alt['code']}) {dep}~{ret}: 조건에 맞는 항공편 없음")
                except Exception as e:  # noqa: BLE001
                    self._log(w["id"], "warn", f"대체 공항 {alt['name']}: {e}")
                self._alt_cache[ck] = (time.time(), res)
            if res and (best is None or res["total"] < best["total"]):
                best = res
        if best:
            best = dict(best, save=ref_price - best["total"])
            return best if best["save"] >= 5000 else None
        return None

    def _party_check(self, w, best: Offer, dep, ret, force=False) -> dict | None:
        """Cheap seats often run out after one or two: re-check the same trip for the travelling party
        (Naver, free; its prices are per person) and see whether the per-person price still holds."""
        self._step(w, f"{max(int(w.get('party_size', 2) or 0), int(w['adults']))}명 기준 가격 확인", advance=False)
        n = max(int(w.get("party_size", 2) or 0), int(w["adults"]))
        if n <= 1 or not w.get("sources", {}).get("naver"):
            return None
        ck = (w["id"], dep, ret or "", n)
        ts, cached = self._party_cache.get(ck, (0, None))
        if not force and time.time() - ts < 12 * 3600:
            return cached
        res = None
        try:
            offers = self.src.naver(dict(w, _search_adults=n), dep, ret or "")
            offers = [o for o in offers if passes_time_filter(o, w.get("outbound_hours"), w.get("return_hours"))]
            if w["nonstop_only"]:
                offers = [o for o in offers if not o.stops]
            self._enrich(offers)
            self._apply_bags(dict(w, adults=1), offers)       # per-person price incl. one person's bags
            if offers:
                def sig(o):
                    return tuple((l.get("airline", ""), (l.get("dep") or "")[11:16]) for l in (o.extra.get("legs") or []))
                same = [o for o in offers if sig(o) and sig(o) == sig(best)]
                pick = min(same or offers, key=lambda o: o.price)
                res = {"n": n, "per_person": pick.price, "diff": pick.price - best.price, "same_flight": bool(same),
                       "url": pick.url, "airline": pick.airline}
        except SourceError as e:
            self._log(w["id"], "warn", f"{n}명 가격 확인: {e}")
        self._party_cache[ck] = (time.time(), res)
        return res

    @staticmethod
    def _google_prior(insights, best) -> dict | None:
        """Google's own price history and usual range for these dates (bag-less, per person). Lets the
        verdict work from the first check instead of waiting for three days of our own records."""
        if not insights:
            return None
        bag = (best.extra.get("bag") or 0) if best else 0
        hist = [{"price": float(p) + bag, "ts": float(t)} for t, p in (insights.get("price_history") or [])[-60:]
                if p]
        rng = insights.get("typical_price_range")
        return {"history": hist, "typical": [rng[0] + bag, rng[1] + bag] if rng and len(rng) == 2 else None}

    def _grade_now(self, w, key, price, detail, before=None) -> dict | None:
        before = before or time.time()
        hist = self.db.history(w["id"], key, "best", before=before)
        gp = detail.get("gprior") or {}
        g = detector.price_grade(price, hist, self.db.all_time_min(w["id"], key, "best", before=before),
                                 detail.get("expected"), detail.get("flag"), detail.get("drop_prob"),
                                 gp.get("typical"), gp.get("history"))
        return {"grade": g["grade"], "label": g["label"]} if g else None

    def _value_pick(self, offers) -> dict | None:
        pk = value.pick(offers)
        if not pk:
            return None
        o = pk["offer"]
        return {"price": o.price, "extra_cost": pk["extra"], "why": pk["why"], "cheapest_cons": pk["cheapest_cons"],
                "source": o.source, "agent": o.agent, "url": o.url, "legs": o.extra.get("legs") or [],
                "bag": o.extra.get("bag"), "base": o.extra.get("base")}

    def _confirm_mega(self, w, v, best, per, dep, ret):
        """A once-in-a-while price must hold up: another site agrees within 10%, or a fresh search of the
        same site still shows it (within 3%). Otherwise the alert is downgraded to a normal deal."""
        self._step(w, f"역대급 후보 {fmt(best.price)}: 다시 확인 중", advance=False)
        others = [o for k, o in per.items() if k != best.source]
        if any(o.price <= best.price * 1.10 for o in others):
            v.reasons.append("다른 사이트에서도 비슷한 가격 확인")
            return True
        if best.source in ("skyscanner", "naver") or (best.source == "google" and self.google_spare()):
            try:
                again, _, _ = self._collect_once(dict(w, sources={best.source: True}), dep, ret)
                self._enrich(again)
                self._apply_bags(w, again)
                low = self._best(again)
                if low and low.price <= best.price * 1.03:
                    v.reasons.append("재조회로 가격 확인")
                    return True
            except Exception as e:  # noqa: BLE001
                self._log(w["id"], "warn", f"역대급 재확인 실패: {e}")
        v.tier = "deal"
        v.reasons.append("역대급 가격이 재확인되지 않아 특가로 알림")
        return False

    def _nearby_dates(self, w, pairs, n: int | None = None) -> dict:
        """For fixed dates: one-way price calendars around the dates (±n days) to spot a cheaper
        nearby combination. Uses Skyscanner's calendar in monitor mode, so it costs very little."""
        n = int(w.get("nearby_days", 2) if n is None else n)
        rt_pairs = [(d, r) for d, r in pairs if r]
        if n <= 0 or not rt_pairs or not w.get("sources", {}).get("skyscanner"):
            return {}
        t = today()
        deps = [dt.date.fromisoformat(d) for d, _ in rt_pairs]
        rets = [dt.date.fromisoformat(r) for _, r in rt_pairs]
        out_s, out_e = max(min(deps) - dt.timedelta(days=n), t + dt.timedelta(days=1)), max(deps) + dt.timedelta(days=n)
        back_s, back_e = max(min(rets) - dt.timedelta(days=n), t + dt.timedelta(days=1)), max(rets) + dt.timedelta(days=n)
        donor = calendar_donor(w, self.s.watches())
        if donor and self.db.last_run(donor["id"]) and time.time() - self.db.last_run(donor["id"]) < 36 * 3600:
            same = donor["origin"] == w["origin"]
            out = self.db.calendar(donor["id"], "out" if same else "back")
            back = self.db.calendar(donor["id"], "back" if same else "out")
        else:
            out, back = self._own_nearby_calendars(w, out_s, out_e, back_s, back_e)
            if out is None:
                return {}

        result = {}
        for d, r in rt_pairs:
            if d not in out or r not in back:
                continue
            base = out[d]["price"] + back[r]["price"]
            d0, r0 = dt.date.fromisoformat(d), dt.date.fromisoformat(r)
            best = None
            for i in range(-n, n + 1):
                for j in range(-n, n + 1):
                    if i == 0 and j == 0:
                        continue
                    dd, rr = (d0 + dt.timedelta(days=i)).isoformat(), (r0 + dt.timedelta(days=j)).isoformat()
                    if dd <= t.isoformat() or rr <= dd or dd not in out or rr not in back:
                        continue
                    tot = out[dd]["price"] + back[rr]["price"]
                    if best is None or tot < best[0]:
                        best = (tot, dd, rr)
            if best and base - best[0] >= max(15000, base * 0.06):
                result[(d, r)] = {"dep": best[1], "ret": best[2], "save": base - best[0], "pct": (base - best[0]) / base * 100,
                                  "url": links.skyscanner(w["origin"], w["destination"], best[1], best[2], w["adults"])}
        return result

    def _own_nearby_calendars(self, w, out_s, out_e, back_s, back_e):
        """Skyscanner one-way calendars around the dates, refreshed at most once a day (monitor mode)."""
        have = self.db.calendar(w["id"], "nout")
        fresh = have and time.time() - max(r["ts"] or 0 for r in have.values()) < 20 * 3600
        if not fresh:
            try:
                for direction, o, d, a, b in (("nout", w["origin"], w["destination"], out_s, out_e),
                                              ("nback", w["destination"], w["origin"], back_s, back_e)):
                    rows = self.src.calendar(w, o, d, a.isoformat(), b.isoformat(), f"fh-{w['id']}-{direction}", not have)
                    for r in rows:
                        self.db.upsert_calendar(w["id"], direction, r["date"], r["price"], r.get("url"))
            except SourceError as e:
                self._log(w["id"], "warn", f"주변 날짜 캘린더: {e}")
                return None, None
        return self.db.calendar(w["id"], "nout"), self.db.calendar(w["id"], "nback")

    # ------------------------------------------------------------------ alert feedback
    def mute_rules(self, w) -> list[dict]:
        """From 👎 votes: an airline or a departure-time band the user keeps rejecting for this watch.
        Only ordinary deal alerts are held back; record deals and error fares always come through."""
        votes = self.db.votes(w["id"])
        rules = []
        for field, label in (("airline", "항공사"), ("hour", "출발 시간대")):
            agg: dict = {}
            for v in votes:
                val = v[field]
                if field == "hour":
                    val = None if val is None else int(val) // 3 * 3
                if val in (None, ""):
                    continue
                a = agg.setdefault(val, [0, 0])
                a[0 if v["vote"] > 0 else 1] += 1
            need = 2 if field == "airline" else 3
            for val, (up, down) in agg.items():
                if down >= need and down > up * 2:
                    txt = val if field == "airline" else f"{val}~{val + 3}시 출발"
                    rules.append({"field": field, "value": val, "label": f"{label} {txt}", "up": up, "down": down})
        return rules

    def muted(self, w, airline, hour) -> str | None:
        for r in self.mute_rules(w):
            if r["field"] == "airline" and airline and r["value"] == airline:
                return r["label"]
            if r["field"] == "hour" and hour is not None and r["value"] == int(hour) // 3 * 3:
                return r["label"]
        return None

    def poll_feedback(self):
        """Pick up 👍/👎 presses on alerts (Telegram callback buttons)."""
        tok = self.s.get("telegram_token")
        if not tok or not self.s.get("telegram_chat_id"):
            return
        off = self.s.get("tg_offset")
        try:
            ups = notify.telegram_updates(tok, off)
        except Exception:  # noqa: BLE001
            return
        last = None
        for u in ups:
            last = u["update_id"]
            cq = u.get("callback_query")
            if not cq:
                continue
            parts = (cq.get("data") or "").split(":")
            if len(parts) == 3 and parts[0] == "fb":
                good = parts[1] == "1"
                try:
                    self.db.set_vote(int(parts[2]), 1 if good else -1)
                except ValueError:
                    continue
                try:
                    notify.telegram_answer(tok, cq["id"], "고마워요! 비슷한 알림을 계속 보낼게요" if good
                                           else "반영했어요. 비슷한 알림은 줄일게요")
                except Exception:  # noqa: BLE001
                    pass
        if last is not None:
            self.s.set("tg_offset", last + 1)

    # ------------------------------------------------------------------ learned timing
    def drop_info(self) -> dict:
        ts, info = getattr(self, "_drop_cache", (0, None))
        if info is None or time.time() - ts > 6 * 3600:
            try:
                info = detector.drop_hours(self.db.drop_rows(90))
            except Exception:  # noqa: BLE001
                info = {"weights": [0] * 168, "events": 0, "hot": set()}
            self._drop_cache = (time.time(), info)
        return info

    def hot_hour_now(self) -> bool:
        """Is now (or the coming hour) one of the hours when prices have usually fallen?"""
        hot = self.drop_info()["hot"]
        if not hot:
            return False
        lt = time.localtime()
        i = lt.tm_wday * 24 + lt.tm_hour
        return i in hot or (i + 1) % 168 in hot

    def route_airlines(self, w) -> set[str]:
        """Airlines actually seen on this watch's route lately (from stored best offers and alternatives)."""
        names = set()
        for r in self.db.latest(w["id"], 40):
            d = r.get("detail") or {}
            if isinstance(d, str):
                try:
                    d = json.loads(d)
                except ValueError:
                    d = {}
            for l in (d.get("extra") or {}).get("legs") or []:
                a = airlines.find(l.get("airline", ""))
                if a:
                    names.add(a[0])
            for alt in d.get("alts") or []:
                for l in alt.get("legs") or []:
                    a = airlines.find(l.get("airline", ""))
                    if a:
                        names.add(a[0])
        return names

    def season_for(self, w) -> list[dict]:
        """Sale seasons running now (or starting within a week) for airlines that fly this route."""
        cache = self.__dict__.setdefault("_season_cache", {})
        ts, val = cache.get(w["id"], (0, None))
        if val is not None and time.time() - ts < 3600:
            return val
        val = self._season_for(w)
        cache[w["id"]] = (time.time(), val)
        return val

    def _season_for(self, w) -> list[dict]:
        learned = self.db.sale_events()
        out = []
        for al in self.route_airlines(w):
            st = sale_seasons.status(al, learned.get(al, []))
            if st and (st["active"] or st["soon"]):
                out.append(dict(st, airline=al))
        return out

    def deal_pct(self, w) -> float:
        """The watch's deal threshold, nudged once a day toward its target number of alerts a month:
        too many alerts -> stricter, too few (after two weeks) -> looser. Record (역대급) rules are untouched."""
        base = float(w["deal_pct"])
        target = int(w.get("alerts_target", 4) or 0)
        tune = dict(self.s.get("tune") or {})
        cur = tune.get(w["id"], {"adj": 0.0, "ts": 0})
        if not target:
            return base
        if time.time() - cur.get("ts", 0) > 20 * 3600:
            n = self.db.count_alerts(w["id"], days=30, tiers=("deal", "mega"))
            age = self.db.first_obs_ts(w["id"])
            adj = float(cur.get("adj", 0))
            if n > target * 1.5:
                adj += 3
            elif n < target * 0.5 and age and time.time() - age > 14 * 86400:
                adj -= 2
            adj = min(max(adj, -7.0), 15.0)
            adj = min(adj, float(w["mega_pct"]) - 5 - base)        # stay below the record threshold
            adj = max(adj, 8 - base)
            cur = {"adj": adj, "ts": time.time()}
            tune[w["id"]] = cur
            self.s.set("tune", tune)
        return base + float(cur.get("adj", 0))

    def effective_interval(self, w) -> float:
        """Check more often when departure is close or prices are moving, less when quiet and far off."""
        base = float(w.get("interval_hours") or 12)
        if not w.get("adaptive", True):
            return base
        factor = 1.0
        if w["mode"] == "fixed":
            t = today().isoformat()
            future = [p[0] for p in w.get("date_pairs", []) if p and p[0] > t]
            if future:
                dl = (dt.date.fromisoformat(min(future)) - today()).days
                if dl <= 21:
                    factor *= 0.5
                elif dl > 60:
                    factor *= 1.5
        rows = [r["price"] for r in self.db.latest(w["id"], 60) if r["source"] in ("best", "combo")][:8]
        if len(rows) >= 4:
            mean = sum(rows) / len(rows)
            cv = (sum((x - mean) ** 2 for x in rows) / len(rows)) ** 0.5 / mean if mean else 0
            if cv > 0.05:
                factor *= 0.7
            elif cv < 0.01 and len(rows) >= 6:
                factor *= 1.3
        if self.hot_until.get(w["id"], 0) > time.time():
            factor *= 0.5                      # just dropped / related sale notice: look again sooner
        elif self.season_for(w):
            factor *= 0.7                      # an airline on this route usually runs its big sale about now
        elif w["mode"] == "flex" and w.get("sources", {}).get("skyscanner") and self.apify_spare():
            factor *= 0.5                      # Apify money to spare this month: refresh the calendar twice as often
        if factor < 1 and w.get("sources", {}).get("google") and not self.google_spare():
            factor = 1.0                       # don't burn the free Google quota faster
        return round(min(max(base * factor, max(3.0, base * 0.5)), base * 2), 1)

    def _one_way_combo(self, w, d, r, hot: bool = False) -> dict | None:
        """Cheapest outbound + cheapest return bought as separate one-way tickets, mixing sites
        (Naver and Google every run, Skyscanner too when a deal is being confirmed), with the watch's
        conditions applied (time windows, nonstop, bags)."""
        srcs = w.get("sources", {})
        use = [k for k in ("naver", "google") if srcs.get(k) and (k != "google" or self.google_spare())]
        use += ["skyscanner"] if hot and srcs.get("skyscanner") else []
        if not use:
            return None
        oh, rh = w.get("outbound_hours"), w.get("return_hours")
        wrap = bool(rh and int(rh[0]) > int(rh[1]))
        out_w = dict(w, return_hours=None)
        back_w = dict(w, origin=w["destination"], destination=w["origin"], return_hours=None,
                      outbound_hours=[int(rh[0]), 23] if wrap else rh)
        jobs = [("out", out_w, d), ("back", back_w, r)]
        if wrap:
            nxt = (dt.date.fromisoformat(r) + dt.timedelta(days=1)).isoformat()
            jobs.append(("back", dict(back_w, outbound_hours=[0, int(rh[1])]), nxt))
        found = {"out": [], "back": []}
        for side, ww, day in jobs:
            for src in use:
                if src == "google" and side == "back" and day != r:
                    continue                      # keep Google's free quota for the main dates
                try:
                    if src == "google":
                        o, _ = self.src.google(ww, day, "")
                    else:
                        o = getattr(self.src, src)(ww, day, "")
                    self._track(w, src, True)
                except SourceError as e:
                    self._track(w, src, False, str(e))
                    self._log(w["id"], "warn", f"편도 확인 {SOURCE_NAMES[src]}: {e}")
                    continue
                o = [x for x in o if passes_time_filter(x, ww.get("outbound_hours"), None)]
                if w["nonstop_only"]:
                    o = [x for x in o if not x.stops]
                found[side] += o
        if not found["out"] or not found["back"]:
            return None
        for side in found:
            self._enrich(found[side])
            self._apply_bags(w, found[side])
        o_, b_ = self._best(found["out"]), self._best(found["back"])
        return {"price": o_.price + b_.price, "ret": b_.depart_date, "out": o_.to_dict(), "back": b_.to_dict(),
                "out_url": o_.url, "back_url": b_.url,
                "sources": [o_.source, b_.source]}

    # ------------------------------------------------------------------ public
    def check_watch(self, w: dict) -> str:
        srcs = sum(bool(w.get("sources", {}).get(k)) for k in ("google", "skyscanner", "naver"))
        if w["mode"] == "fixed":
            pairs = [p for p in w.get("date_pairs", []) if p and p[0] > today().isoformat()]
            total = max(1, len(pairs) * (srcs + 1) + 2 + sum(2 for p in pairs if len(p) > 1 and p[1]))
        else:
            total = 6 + srcs
        self._prog[w["id"]] = {"done": 0, "total": total}
        self._live_min.pop(w["id"], None)
        w = dict(w, _o0=w["origin"], _d0=w["destination"])
        self.on_event("start", {"watch_id": w["id"]})
        self._step(w, f"'{w['name']}' 확인 시작", advance=False)
        try:
            msg = self._check_flex(w) if w["mode"] == "flex" else self._check_fixed(w)
            try:
                jp = self._jp_site_check(w)
            except Exception as e:  # noqa: BLE001 - optional extra, never breaks the check
                jp = ""
                self._log(w["id"], "warn", f"일본 사이트 비교 실패: {e}")
            msg += jp
            self._log(w["id"], "ok", msg)
            self._track(w, "_run", True)
            return msg
        except SourceError as e:
            self._log(w["id"], "error", str(e))
            self._track(w, "_run", False, str(e))
            return str(e)
        except Exception as e:
            self._log(w["id"], "error", f"오류: {e}\n{traceback.format_exc(limit=3)}")
            self._track(w, "_run", False, str(e))
            return f"오류: {e}"
        finally:
            self._prog.pop(w["id"], None)
            self._live_min.pop(w["id"], None)
            self.on_event("progress", {"watch_id": w["id"], "text": "확인 끝", "ts": time.time(), "frac": 1.0})
            self.on_event("done", {"watch_id": w["id"]})

    JP_SITE_EVERY = 2 * 86400    # one extra Google search per Japan-departure watch every 2 days

    def _jp_site_check(self, w, force=False) -> str:
        """Watches leaving Japan: price the current cheapest dates once more as a Japanese customer
        (Japanese Google Flights, yen), converted at today's rate. Japanese sites/airline sites in yen
        are sometimes cheaper than the Korean-won price for the very same flight."""
        if not baggage.in_japan(w.get("_o0") or w["origin"]) or not w.get("sources", {}).get("google", True):
            return ""
        if not self.s.get("serpapi_key"):
            return ""
        last = dict(self.s.get("jp_site_last") or {})
        if not force and time.time() - float(last.get(w["id"], 0)) < self.JP_SITE_EVERY:
            return ""
        if not force and not self.google_spare():
            return ""
        suffix = "|bag" if w.get("include_bag") else ""
        fresh = [r for r in self.db.latest(w["id"], 80)
                 if r["source"] == "best" and time.time() - r["ts"] < 3600 and r["key"].endswith(suffix)
                 and (suffix or not r["key"].endswith("|bag")) and r["depart"]]
        if not fresh:
            return ""
        ref = min(fresh, key=lambda r: r["price"])
        dep, ret = ref["depart"], ref["ret"] or ""
        self._step(w, "일본 사이트(엔화) 가격 비교 중", advance=False)
        offers, _ = self.src.google_jp(w, dep, ret)
        last[w["id"]] = time.time()
        self.s.set("jp_site_last", last)
        offers = [o for o in offers if passes_time_filter(o, w.get("outbound_hours"), None)]
        if w.get("nonstop_only"):
            offers = [o for o in offers if not o.stops]
        if not offers:
            return ""
        per_yen = self.fx_rates().get("JPY") or baggage.FALLBACK_KRW["JPY"]
        for o in offers:
            o.extra["jpy"] = o.price
            o.price = round(o.price * per_yen)
        self._apply_bags(w, offers)
        best = self._best(offers)
        if w.get("adults", 1) > 1:
            best_total = best.price * int(w["adults"])
        else:
            best_total = best.price
        diff = ref["price"] - best_total
        detail = {"jpy": best.extra["jpy"] * max(int(w.get("adults", 1)), 1), "krw": best_total,
                  "rate": per_yen, "kr_price": ref["price"], "diff": diff, "airline": best.airline,
                  "depart_time": best.depart_time, "bag": best.extra.get("bag")}
        self.db.add_obs(w["id"], ref["key"], "jpsite", best_total, dep, ret, best.url, detail)
        yen = f"¥{detail['jpy']:,.0f}"
        if diff >= max(10000, ref["price"] * 0.05):
            sig = f"{w['id']}|{ref['key']}|{round(best_total, -3)}"
            sent = {k: v for k, v in (self.s.get("jp_site_sent") or {}).items() if time.time() - v < 3 * 86400}
            if sig not in sent:
                dates = f"{dep[5:].replace('-', '/')}" + (f" ~ {ret[5:].replace('-', '/')}" if ret else " 편도")
                title = f"🇯🇵 {w['name']}: 일본 사이트가 {diff:,.0f}원 더 싸요"
                body = "\n".join([
                    f"<b>{html.escape(title)}</b>",
                    f"{dates}  {html.escape(best.airline or '')}",
                    f"일본 판매가 {yen} ≈ {fmt(best_total)}  ·  한국 판매가 {fmt(ref['price'])}",
                    f"환율 1엔 = {per_yen:.2f}원 기준, 카드 해외결제 수수료는 별도예요",
                ])
                self._send(body, url=best.url)
                self.db.add_alert(w["id"], ref["key"], "jpsite", best_total, title, body, best.url)
                sent[sig] = time.time()
                self.s.set("jp_site_sent", sent)
            return f" · 🇯🇵 일본 사이트 {yen} ({diff:,.0f}원 쌈)"
        return f" · 일본 사이트 {yen}" + (f" ({-diff:,.0f}원 비쌈)" if diff < 0 else "")

    def check_sales(self) -> str:
        kws = self.s.get("sale_keywords") or []
        found = 0
        for page in self.s.get("sale_pages") or []:
            if not page.get("enabled", True):
                continue
            url = page["url"]
            try:
                lines = self.src.sale_lines(url, kws)
                self.db.add_source_event("sales", True)
            except SourceError as e:
                self._log("__sales__", "warn", f"{page['name']}: {e}")
                self.db.add_source_event("sales", False, f"{page['name']}: {e}")
                continue
            known = self.db.sale_known(url)
            hashes = {sales.line_hash(l): l for l in lines}
            new = [l for h, l in hashes.items() if h not in known]
            self.db.sale_mark(url, list(hashes))
            if not known:
                self._log("__sales__", "ok", f"{page['name']}: 첫 확인, 현재 공지 {len(lines)}건 기록")
                continue
            if not new:
                continue
            found += len(new)
            for l in new:
                al = sale_seasons.airline_in(f"{page['name']} {l}")
                if al:
                    self.db.add_sale_event(al, "sales", l)
            body = "\n".join(f"• {html.escape(l)}" for l in new[:6])
            text = f"📣 새 특가 공지\n<b>{html.escape(page['name'])}</b>\n{body}"
            hits = self.watches_for_sale(new)
            if hits:
                self.sale_hits.update(w_["id"] for w_ in hits)
                for w_ in hits:
                    self.hot_until[w_["id"]] = time.time() + 24 * 3600
                text += "\n\n🔎 관련 감시 바로 확인: " + ", ".join(html.escape(w_["name"]) for w_ in hits)
            title = f"새 특가 공지 · {page['name']}"
            self.db.add_alert("__sales__", url, "sale", None, title, text, url)
            self.on_event("alert", {"watch_id": "__sales__", "tier": "sale", "title": title, "url": url})
            self._send(text, url, "공지 페이지 열기")
            if self.s.get("toast", True):
                try:
                    notify.toast(title, "\n".join(new[:3]), url, self.icon_path)
                except Exception:
                    pass
        msg = f"특가 페이지 확인 완료, 새 공지 {found}건"
        self._log("__sales__", "ok", msg)
        return msg

    # ------------------------------------------------------------------ deal communities
    def clean_feed_alerts(self):
        """Remove community alerts that the current (stricter) matching would not have sent."""
        ws = self.s.watches()
        regions = self.s.get("explore_regions") or ("KR", "JP")
        for a in self.db.alerts_of("__feeds__"):
            title = (a["title"] or "").split(" · ", 1)[-1]
            if not feeds.match(title, ws) and not feeds.match_origin(title, regions):
                self.db.delete_alert(a["id"])

    def check_feeds(self) -> str:
        """New posts on deal communities that mention a watched route -> alert now and check that watch."""
        ws = self.s.watches()
        found = 0
        paused = dict(self.s.get("feed_paused") or {})
        for fd in self.s.get("feeds") or feeds.DEFAULT_FEEDS:
            if not fd.get("enabled", True):
                continue
            url = fd["url"]
            if paused.get(url, {}).get("until", 0) > time.time():
                continue
            try:
                items = feeds.fetch(url)
                self.db.add_source_event("feeds", True)
                paused.pop(url, None)
            except feeds.Blocked as e:
                # the site does not allow automated readers: leave it alone for a week, not an error
                paused[url] = {"until": time.time() + 7 * 86400, "name": fd["name"], "why": str(e)}
                self._log("__feeds__", "ok", f"{fd['name']}: 자동 접속을 허용하지 않아 7일 쉬어요 ({e})")
                continue
            except SourceError as e:
                self.db.add_source_event("feeds", False, f"{fd['name']}: {e}")
                continue
            known = self.db.sale_known(url)
            ids = {feeds.item_id(it): it for it in items}
            self.db.sale_mark(url, list(ids))
            if not known:                         # first look: remember what is there, report nothing
                continue
            for iid, it in ids.items():
                if iid in known:
                    continue
                al = sale_seasons.airline_in(it["title"])
                if al:
                    self.db.add_sale_event(al, "feeds", it["title"])
                hits = feeds.match(it["title"], ws)
                reg = None if hits else (feeds.match_origin(it["title"], self.s.get("explore_regions") or ("KR", "JP"))
                                         if self.s.get("explore_enabled", True) else None)
                if not hits and not reg:
                    continue
                found += 1
                urgent = feeds.is_urgent(it["title"])
                for w_ in hits:
                    self.patrol_hits.add(w_["id"])
                    self.hot_until[w_["id"]] = time.time() + 24 * 3600
                head = "🚨 <b>에러페어 제보</b>" if urgent else ("🛰 <b>커뮤니티 특가 포착</b>" if hits else
                                                             f"🌏 <b>{'한국' if reg == 'KR' else '일본'} 출발 특가 제보</b>")
                text = f"{head} · {html.escape(fd['name'])}\n{html.escape(it['title'])}"
                if hits:
                    text += "\n\n🔎 바로 확인: " + ", ".join(html.escape(w_["name"]) for w_ in hits)
                title = f"커뮤니티 특가 · {it['title'][:60]}"
                self.db.add_alert("__feeds__", iid, "mega" if urgent else "sale", None, title, text, it.get("link"))
                self.on_event("alert", {"watch_id": "__feeds__", "tier": "sale", "title": title, "url": it.get("link")})
                self._send(text, it.get("link"), "글 열기")
                if urgent:
                    self._urgent(text, it.get("link"), "글 열기")
                if self.s.get("toast", True):
                    try:
                        notify.toast(title, it["title"], it.get("link"), self.icon_path)
                    except Exception:  # noqa: BLE001
                        pass
        self.s.set("feed_paused", paused)
        msg = f"커뮤니티 확인 완료, 관련 글 {found}건"
        self._log("__feeds__", "ok", msg)
        return msg

    # ------------------------------------------------------------------ anywhere from Seoul / Japan
    EXPLORE_ORIGINS = {"ICN": "서울", "KIX": "오사카", "NRT": "도쿄", "FUK": "후쿠오카"}
    EXPLORE_RATIO = 0.75            # 25% under that destination's usual explore price
    EXPLORE_ID = "__explore__"

    def explore(self) -> str:
        """One Google Travel Explore search (cheapest round trip to ~100 destinations), rotating through
        the chosen departure airports. A destination clearly below its own usual price is reported."""
        origins = [o for o in (self.s.get("explore_origins") or ["ICN", "KIX", "NRT"]) if o in self.EXPLORE_ORIGINS]
        if not origins or not self.s.get("serpapi_key"):
            return "탐색할 출발지나 구글 키가 없어요"
        if not self.google_spare():
            return "구글 무료 검색이 얼마 남지 않아 이번에는 건너뛰었어요"
        i = int(self.s.get("explore_next", 0)) % len(origins)
        self.s.set("explore_next", i + 1)
        org = origins[i]
        try:
            rows = google.explore(self.s.get("serpapi_key"), org, self.s.get("currency") or "KRW")
            self.db.add_source_event("google", True)
        except SourceError as e:
            self.db.add_source_event("google", False, f"탐색: {e}")
            self._log(self.EXPLORE_ID, "warn", f"{self.EXPLORE_ORIGINS[org]} 출발 탐색: {e}")
            return str(e)
        found = []
        for d in rows:
            key = f"{org}-{d['code']}"
            hist = self.db.history(self.EXPLORE_ID, key, "explore", days=60)
            self.db.add_obs(self.EXPLORE_ID, key, "explore", d["price"], d["dep"], d["ret"], d["link"], d)
            if len(hist) < 3:
                continue
            med = statistics.median(h["price"] for h in hist)
            an = detector.anomaly(d["price"], hist, med, min(h["price"] for h in hist))
            if not (d["price"] <= med * self.EXPLORE_RATIO or (an and an["kind"] == "error")):
                continue
            last = self.db.last_alert(self.EXPLORE_ID, key)
            if last and time.time() - last["ts"] < 7 * 86400 and d["price"] > (last["price"] or 0) * 0.95:
                continue
            found.append((d, med, an))
        found.sort(key=lambda x: x[0]["price"] / x[1])
        for d, med, an in found[:5]:
            pct = (1 - d["price"] / med) * 100
            head = "🚨 <b>오류 운임 의심</b>" if an and an["kind"] == "error" else "🌏 <b>출발지 특가</b>"
            stops = "직항" if not d.get("stops") else f"{d['stops']}회 경유"
            text = (f"{head} · {self.EXPLORE_ORIGINS[org]} 출발\n✈️ {html.escape(d['name'])} ({html.escape(d['country'])}) "
                    f"{d['code']}\n💰 <b>{fmt(d['price'])}</b> 왕복 1인 · 평소보다 {med - d['price']:,.0f}원 (-{pct:.0f}%) 쌈 (평소 {fmt(med)})\n"
                    f"📅 {day_txt(d['dep'])} ~ {day_txt(d['ret'])} · {stops} {html.escape(d.get('airline') or '')}")
            title = f"{self.EXPLORE_ORIGINS[org]} → {d['name']} {fmt(d['price'])}"
            self.db.add_alert(self.EXPLORE_ID, f"{org}-{d['code']}", "deal", d["price"], title, text, d["link"])
            self.on_event("alert", {"watch_id": self.EXPLORE_ID, "tier": "deal", "title": title, "url": d["link"]})
            self._send(text, d["link"], "구글에서 보기")
            if an and an["kind"] == "error":
                self._urgent(text, d["link"], "구글에서 보기")
            if self.s.get("toast", True):
                try:
                    notify.toast(title, f"평소보다 {med - d['price']:,.0f}원 (-{pct:.0f}%) 쌈", d["link"], self.icon_path)
                except Exception:  # noqa: BLE001
                    pass
        msg = f"{self.EXPLORE_ORIGINS[org]} 출발 {len(rows)}곳 확인, 특가 {len(found)}건"
        self._log(self.EXPLORE_ID, "ok", msg)
        return msg

    def explore_snapshot(self, org: str) -> list[dict]:
        """Latest explore prices from one airport with each destination's usual price (for the app)."""
        rows = self.db._all("SELECT key, price, ts, detail FROM observations WHERE watch_id=? AND source='explore' "
                            "AND key LIKE ? AND ts>=? ORDER BY ts", (self.EXPLORE_ID, f"{org}-%", time.time() - 60 * 86400))
        by: dict = {}
        for r in rows:
            by.setdefault(r["key"], []).append(r)
        out = []
        for k, rs in by.items():
            last = rs[-1]
            d = json.loads(last["detail"]) if last["detail"] else {}
            med = statistics.median(x["price"] for x in rs[:-1]) if len(rs) >= 4 else None
            out.append(dict(d, price=last["price"], ts=last["ts"], usual=med,
                            pct=((1 - last["price"] / med) * 100) if med else None))
        return out

    # ------------------------------------------------------------------ quick patrol (free)
    PATROL_DROP = 0.92      # 8% under the last confirmed best -> run the full check now

    def patrol(self) -> str:
        """Between full checks: a quick Naver look (free) at each watch's dates. A price clearly under
        the last confirmed best, or an anomaly, triggers the full check (with all sites and confirmation)."""
        hits = []
        t = today().isoformat()
        for w in self.s.watches():
            if not w.get("enabled") or not w.get("sources", {}).get("naver"):
                continue
            pairs = []
            if w["mode"] == "fixed":
                pairs = [(p[0], p[1] if len(p) > 1 else "") for p in w.get("date_pairs", []) if p and p[0] > t]
            else:
                out, back = self.db.calendar(w["id"], "out"), self.db.calendar(w["id"], "back")
                grid = detector.round_trip_grid(out, back, w["flex_trip_min"], w["flex_trip_max"])
                pairs = [(d, g["ret"]) for d, g in sorted(grid.items(), key=lambda kv: kv[1]["price"]) if d > t][:2]
            for dep, ret in pairs:
                try:
                    o = self.src.naver(w, dep, ret)
                    self._track(w, "naver", True)
                except SourceError as e:
                    self._track(w, "naver", False, str(e))
                    continue
                o = [x for x in o if passes_time_filter(x, w.get("outbound_hours"), w.get("return_hours"))]
                if w["nonstop_only"]:
                    o = [x for x in o if not x.stops]
                self._apply_bags(w, o)
                best = self._best(o)
                if not best:
                    continue
                pkey = f"{dep}|{ret}" + ("|bag" if w.get("include_bag") else "")
                self.db.add_obs(w["id"], pkey, "patrol", best.price, dep, ret, best.url)
                if w["mode"] == "fixed":
                    key = pkey
                    hist = self.db.history(w["id"], key, "best")
                else:
                    last = self.db.latest_best(w["id"], "best")
                    hist = self.db.history(w["id"], last["key"], "best") if last else []
                if not hist:
                    continue
                ref = hist[-1]["price"]
                an = detector.anomaly(best.price, hist, detector.daily_baseline(hist), min(h["price"] for h in hist))
                if best.price <= ref * self.PATROL_DROP or an:
                    hits.append(w)
                    self.patrol_hits.add(w["id"])
                    self.hot_until[w["id"]] = time.time() + 12 * 3600
                    self._log(w["id"], "ok", f"순찰: {day_txt(dep)} 네이버 {fmt(best.price)} (직전 {fmt(ref)}) → 전체 확인")
                    break
        return f"순찰 완료, 전체 확인 {len(hits)}건"

    def pop_patrol_hits(self) -> list[str]:
        ids, self.patrol_hits = list(self.patrol_hits), set()
        return ids

    def watches_for_sale(self, lines: list[str]) -> list[dict]:
        """Enabled watches whose route (city, airport code, English name, or a foreign country) appears
        in new sale-notice lines."""
        text = " ".join(lines).lower()
        out = []
        for w in self.s.watches():
            if not w.get("enabled"):
                continue
            terms = set()
            for code in (w["origin"], w["destination"]):
                p = places.BY_CODE.get((code or "").upper())
                terms.add(code.lower())
                if p:
                    terms |= {p.name.split()[0].lower(), p.en.lower()}
                    if p.country != "한국":
                        terms.add(p.country.lower())
            if any(t and len(t) >= 2 and t in text for t in terms):
                out.append(w)
        return out

    def pop_sale_hits(self) -> list[str]:
        ids, self.sale_hits = list(self.sale_hits), set()
        return ids

    # ------------------------------------------------------------------ daily summary
    def _watch_line(self, w) -> tuple[str, str | None]:
        """One summary block for a watch + the URL of its current best."""
        now = time.time()
        src = "best"
        rows = [r for r in self.db.latest(w["id"], 400) if r["source"] == src
                and r["key"].endswith("|bag") == bool(w.get("include_bag"))]
        if w["mode"] == "flex":
            combos = [r for r in self.db.latest(w["id"], 400) if r["source"] == "combo"
                      and r["key"].endswith("|bag") == bool(w.get("include_bag"))]
            if combos and (not rows or combos[0]["price"] < rows[0]["price"]):
                src, rows = "combo", combos
        if w["mode"] == "flex" and not rows:  # no round-trip check yet -> show the one-way candidate
            src = "calendar"
            rows = [r for r in self.db.latest(w["id"], 400) if r["source"] == src
                    and r["key"].endswith("|bag") == bool(w.get("include_bag"))]
        logs = [l for l in self.db.recent_logs(400) if l["watch_id"] == w["id"]]
        status = ""
        if logs and logs[0]["level"] == "error":
            status = f"\n   ⚠️ 마지막 확인 실패: {html.escape(logs[0]['message'].splitlines()[0][:80])}"
        if not rows:
            return f"• <b>{html.escape(w['name'])}</b>\n   아직 가격 기록 없음{status}", None
        latest_by_key = {}
        for r in rows:  # rows are newest first
            latest_by_key.setdefault(r["key"], r)
        cur = min(latest_by_key.values(), key=lambda r: r["price"])
        day_ago = [r for r in rows if r["key"] == cur["key"] and now - 36 * 3600 <= r["ts"] <= now - 12 * 3600]
        low30 = self.db.history(w["id"], cur["key"], src, days=30)
        low = min((r["price"] for r in low30), default=cur["price"])
        diff = ""
        if day_ago:
            dlt = cur["price"] - day_ago[0]["price"]
            pct_ = abs(dlt) / day_ago[0]["price"] * 100 if day_ago[0]["price"] else 0
            diff = " (어제와 같음)" if abs(dlt) < 1 else (
                f" (어제보다 {'▲' if dlt > 0 else '▼'}{abs(dlt):,.0f}원 {'+' if dlt > 0 else '-'}{pct_:.1f}%)")
        dates = f"{cur['depart']}~{cur['ret']}" if cur["ret"] else (cur["depart"] or "")
        low_txt = " · 30일 최저 갱신!" if cur["price"] <= low else f" · 30일 최저 {fmt(low)}"
        kind = {"calendar": "편도 2장 합계 (조건 확인 전)", "combo": "편도 2장 (따로 예약)"}.get(src, "왕복")
        d = {}
        try:
            d = json.loads(cur.get("detail") or "{}")
        except ValueError:
            pass
        legs = (d.get("extra") or {}).get("legs") or []
        if src == "combo":
            legs = ((d.get("out") or {}).get("extra", {}).get("legs") or [])[:1] + \
                   ((d.get("back") or {}).get("extra", {}).get("legs") or [])[:1]
        fl = " / ".join(f"{l.get('flight') or l.get('airline', '')} {l.get('dep', '')[11:16]}" for l in legs if l)
        when = f"{day_txt(cur['depart'])} → {day_txt(cur['ret'])}" if cur["ret"] else day_txt(cur["depart"] or "")
        g = detector.price_grade(cur["price"], [h for h in self.db.history(w["id"], cur["key"], src) if h["ts"] < cur["ts"] - 1],
                                 self.db.all_time_min(w["id"], cur["key"], src, before=cur["ts"] - 1), d.get("expected"), d.get("flag"),
                                 d.get("drop_prob"))
        gl = f"\n{detector.GRADE_EMOJI[g['grade']]} <b>{g['label']}</b> · {g['reason']}" if g and g["grade"] else ""
        return (f"<b>{html.escape(w['name'])}</b>\n💰 <b>{fmt(cur['price'])}</b> {kind}{diff}{gl}\n📅 {when}"
                + (f"\n✈️ {html.escape(fl)}" if fl else "") + f"\n📉{low_txt.replace(' · ', ' ')}"
                + (f"\n🧭 {d['signal']['label']} · {d['signal']['reason']}" if d.get("signal") else "")
                + (f"\n📆 {day_txt(d['nearby']['dep'])} → {day_txt(d['nearby']['ret'])} 이면 약 {fmt(d['nearby']['save'])} 더 저렴"
                   if d.get("nearby") else "") + status,
                cur.get("url"))

    def send_check_result(self, w):
        """After '지금 확인' / '전체 확인': the watch's current best and verdict, so a check always
        answers on the phone too (deal alerts still come separately when a deal is found)."""
        try:
            line, url = self._watch_line(w)
        except Exception as e:  # noqa: BLE001
            self._log(w["id"], "warn", f"확인 결과 전송 실패: {e}")
            return
        if self._send("🔎 <b>확인 결과</b>\n" + line, url, "최저가 열기" if url else None):
            self._log(w["id"], "ok", "확인 결과를 텔레그램으로 보냈어요")

    def daily_summary(self) -> str:
        ws = [w for w in self.s.watches() if w.get("enabled")]
        rule = "━━━━━━━━━━━━━━━"
        lines = [f"☀️ <b>FAREHUNT 아침 요약</b> · {day_txt(dt.date.today().isoformat())}", rule]
        for i, w in enumerate(ws):
            if i:
                lines.append("")
            lines.append(self._watch_line(w)[0])
        if not ws:
            lines.append("켜진 감시가 없어요")
        usage = []
        try:
            left = self.src.serp_left()
            if left is not None:
                usage.append(f"구글 남은 검색 {left}회")
                if left < 25:
                    self._fault("serp_quota", "구글(SerpApi) 무료 검색이 거의 다 떨어졌어요",
                                f"남은 횟수 {left}회. 구글 확인 주기를 늘리거나 다음 달까지 꺼두세요.")
        except Exception as e:
            usage.append("구글 사용량 확인 실패")
            self._fault("serp_key", "구글(SerpApi) 키 확인 실패", str(e)[:200])
        try:
            used = self.src.apify_usage()
            if used is not None:
                usage.append(f"Apify 이번 달 ${used:.2f}/$5")
                if used > 4.5:
                    self._fault("apify_quota", "Apify 무료 사용량($5)을 거의 다 썼어요",
                                f"이번 달 ${used:.2f} 사용. 넘으면 유료 청구될 수 있어요.")
        except Exception as e:
            usage.append("Apify 사용량 확인 실패")
            self._fault("apify_key", "Apify 토큰 확인 실패", str(e)[:200])
        alerts = [a for a in self.db.recent_alerts(50) if time.time() - a["ts"] < 86400 and a["tier"] in ("deal", "mega")]
        if alerts:
            lines.append(f"\n🔔 지난 24시간 특가 알림 {len(alerts)}건")
        if usage:
            lines += [rule, "📊 " + " · ".join(usage)]
        text = "\n".join(lines)
        self._send(text)
        token, chat = self.s.get("telegram_token"), self.s.get("telegram_chat_id")
        for w in ws[:4]:
            series = chart.watch_series(self.db, w)
            if not series:
                continue
            img = chart.render(series, w["name"], chart.subtitle(w),
                               forecast=chart.watch_forecast(w, series, self.rise_curve(), self.is_peak))
            try:
                notify.telegram_photo(token, chat, chart.to_png(img), w["name"])
            except Exception as e:
                self.db.log(None, "warn", f"그래프 전송 실패: {e}")
        self.db.log("__summary__", "ok", "아침 요약 전송")
        return text
