"""Runs one check of a watch (or the sale pages / daily summary) and fires alerts."""
from __future__ import annotations

import datetime as dt
import html
import statistics
import time
import traceback
from typing import Callable

from . import baggage, chart, detector, links, notify
from .config import NEXT_DAY_SKY_RESULTS, SKY_RESULTS_PER_SEARCH, Settings
from .db import DB
from .sources import google, naver, sales, skyscanner
from .sources.base import Offer, SourceError, passes_time_filter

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


def leg_lines(label: str, leg: dict) -> list[str]:
    """✈️ 가는 편 · 피치항공 MM 737
       2/7(일) 10:20 KIX → 12:20 GMP · 직항 2시간"""
    head = f"{label} · {html.escape(leg.get('airline') or '항공사 미상')}"
    if leg.get("flight"):
        head += f" {html.escape(leg['flight'])}"
    dep, arr = leg.get("dep", ""), leg.get("arr", "")
    try:
        d0 = dt.date.fromisoformat(dep[:10])
        day = f"{d0.month}/{d0.day}({WEEKDAYS[d0.weekday()]})"
    except ValueError:
        d0, day = None, dep[:10]
    plus = ""
    if d0 and arr[:10] and arr[:10] != dep[:10]:
        try:
            plus = f"(+{(dt.date.fromisoformat(arr[:10]) - d0).days})"
        except ValueError:
            pass
    stops = "직항" if not leg.get("stops") else f"{leg['stops']}회 경유" + (
        f"({', '.join(v for v in leg.get('via', []) if v)})" if leg.get("via") else "")
    info = " · ".join(x for x in [stops, dur_txt(leg.get("dur_min"))] if x)
    body = f"   {day} <b>{dep[11:16]}</b> {leg.get('from', '')} → <b>{arr[11:16]}</b>{plus} {leg.get('to', '')}"
    return [head, body + (f" · {info}" if info else "")]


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
                             w["adults"], w["nonstop_only"], w.get("outbound_hours"),
                             w.get("return_hours"), self.s.get("currency"))

    def google_return(self, w, offer):
        rh = w.get("return_hours")
        if rh and int(rh[0]) > int(rh[1]):
            rh = [int(rh[0]), 23]
        return google.return_leg(self.s.get("serpapi_key"), w["origin"], w["destination"], offer.depart_date,
                                 offer.return_date, offer.extra.get("departure_token"), w["adults"],
                                 w["nonstop_only"], w.get("outbound_hours"), rh,
                                 self.s.get("currency"))

    def skyscanner(self, w, dep, ret, max_results=None):
        max_results = max_results or w.get("_sky_max") or SKY_RESULTS_PER_SEARCH
        return skyscanner.search(self.s.get("apify_token"), self.s.get("apify_actor"), w["origin"],
                                 w["destination"], dep, ret, w["adults"], w["nonstop_only"],
                                 self.s.get("market"), self.s.get("currency"), max_results)

    def calendar(self, w, origin, dest, start, end, monitor_name, reset):
        return skyscanner.calendar(self.s.get("apify_token"), self.s.get("apify_actor"), origin, dest,
                                   start, end, self.s.get("market"), self.s.get("currency"),
                                   monitor_name, reset)

    def naver(self, w, dep, ret):
        return naver.search(w["origin"], w["destination"], dep, ret, w["adults"])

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

    # ------------------------------------------------------------------ helpers
    def _log(self, wid, level, msg):
        self.db.log(wid, level, msg)
        self.on_event("log", {"watch_id": wid, "level": level, "message": msg})

    def _send(self, text, url=None, button="예약 페이지 열기"):
        try:
            notify.telegram_send(self.s.get("telegram_token"), self.s.get("telegram_chat_id"), text, url, button)
            return True
        except Exception as e:
            self.db.log(None, "warn", f"텔레그램 전송 실패: {e}")
            return False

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
        k = (w["id"], src_key)
        if ok:
            self.fail_counts[k] = 0
            return
        n = self.fail_counts.get(k, 0) + 1
        self.fail_counts[k] = n
        if n == FAULT_AFTER or (n >= FAULT_AFTER and n % 10 == 0):
            name = SOURCE_NAMES.get(src_key, "감시 전체")
            self._fault(f"{w['id']}|{src_key}", f"{w['name']} · {name} {n}회 연속 실패", err[:300])

    def _apply_bags(self, w, offers: list[Offer]):
        if not w.get("include_bag"):
            return
        table = self.s.get("bag_fees") or baggage.DEFAULT_BAG_FEES
        legs = 2 if any(o.return_date for o in offers) else 1
        for o in offers:
            if "base" in o.extra:
                continue
            fee, known = baggage.bag_total(o.extra.get("leg_airlines", []), o.airline,
                                           2 if o.return_date else legs, w["adults"], table)
            o.extra.update(base=o.price, bag=fee, bag_known=known)
            o.price += fee

    def _collect_once(self, w, dep, ret) -> tuple[list[Offer], dict, list[str]]:
        offers, insights, errors = [], {}, []
        srcs = w.get("sources", {})
        oh, rh = w.get("outbound_hours"), w.get("return_hours")
        for key in ("google", "skyscanner", "naver"):
            if not srcs.get(key):
                continue
            try:
                if key == "google":
                    o, insights = self.src.google(w, dep, ret)
                else:
                    o = getattr(self.src, key)(w, dep, ret)
                o = [x for x in o if passes_time_filter(x, oh, rh)]
                if w["nonstop_only"]:
                    o = [x for x in o if not x.stops]
                offers += o
                self._track(w, key, True)
            except SourceError as e:
                errors.append(f"{SOURCE_NAMES[key]}: {e}")
                self._track(w, key, False, str(e))
        return offers, insights, errors

    def _collect(self, w, dep, ret) -> tuple[list[Offer], dict, list[str]]:
        """All offers for one date pair. A return window that crosses midnight (e.g. 17~1시) also
        covers flights leaving just after midnight on the next day: those need a second search
        dated ret+1 (Naver, free; a small Skyscanner search only if Naver is off; Google skipped)."""
        rh = w.get("return_hours")
        if not (ret and rh and int(rh[0]) > int(rh[1])):
            offers, insights, errors = self._collect_once(w, dep, ret)
            self._apply_bags(w, offers)
            return offers, insights, errors
        same_day = dict(w, return_hours=[int(rh[0]), 23])
        offers, insights, errors = self._collect_once(same_day, dep, ret)
        nxt = (dt.date.fromisoformat(ret) + dt.timedelta(days=1)).isoformat()
        src = w.get("sources", {})
        # free Naver when it is on; Skyscanner (small search) only as a fallback
        late = dict(w, return_hours=[0, int(rh[1])], _sky_max=NEXT_DAY_SKY_RESULTS,
                    sources={"naver": True} if src.get("naver") else {"skyscanner": bool(src.get("skyscanner"))})
        if any(late["sources"].values()):
            o2, _, e2 = self._collect_once(late, dep, nxt)
            for o in o2:
                o.extra["next_day_return"] = True
            offers += o2
            errors += [f"{e} (다음날 새벽편)" for e in e2]
        self._apply_bags(w, offers)
        return offers, insights, errors

    @staticmethod
    def _best(offers: list[Offer]) -> Offer | None:
        return min(offers, key=lambda o: o.price, default=None)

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
              extra_lines: list[str] | None = None):
        last = self.db.last_alert(w["id"], key)
        if not detector.should_alert(last, verdict.tier, best.price, now=time.time()):
            return False
        self._complete_legs(w, best)
        mega = verdict.tier == "mega"
        head = "🔥 역대급 특가" if mega else "💸 특가"
        dates = best.depart_date + (f" ~ {best.return_date}" if best.return_date else " (편도)")
        bag_note = ""
        if "bag" in best.extra:
            est = "" if best.extra.get("bag_known") else " 추정"
            bag_note = f"  (운임 {fmt(best.extra['base'])} + 수하물{est} {fmt(best.extra['bag'])})"
        lines = [
            head,
            f"<b>{html.escape(w['name'])}</b>",
            f"{w['origin']} → {w['destination']} · {dates} · 성인 {w['adults']}",
            f"<b>{fmt(best.price)}</b>{bag_note}",
        ]
        if verdict.baseline:
            lines.append(f"평소 {fmt(verdict.baseline)}")
        lines.append("근거: " + ", ".join(verdict.reasons))
        info = " · ".join(x for x in [best.agent and f"판매처 {best.agent}", best.airline and f"항공사 {best.airline}"] if x)
        if info:
            lines.append(html.escape(info))
        legs = best.extra.get("legs") or []
        if legs:
            lines.append("")
            lines += leg_lines("✈️ 가는 편", legs[0])
            if len(legs) > 1:
                lines += leg_lines("🛬 오는 편", legs[1])
            elif best.return_date:
                lines.append(f"🛬 오는 편 · {best.return_date} (세부 시간은 예약 페이지에서 확인)")
            lines.append("")
        elif best.depart_time:
            t = f"출발 {best.depart_time.replace('T', ' ')[:16]}"
            if best.return_time:
                t += f" / 귀국 {best.return_time.replace('T', ' ')[:16]}"
            lines.append(t)
        if len(compare) > 1:
            lines.append("비교: " + " / ".join(f"{SOURCE_NAMES.get(k, k)} {fmt(v.price)}" for k, v in compare.items()))
        lines += extra_lines or []
        text = "\n".join(lines)
        title = f"{'역대급 특가' if mega else '특가'} {fmt(best.price)} · {w['name']}"
        plain = f"{w['origin']}→{w['destination']} {dates}\n" + ", ".join(verdict.reasons)

        self.db.add_alert(w["id"], key, verdict.tier, best.price, title, text, best.url)
        self.on_event("alert", {"watch_id": w["id"], "tier": verdict.tier, "title": title, "url": best.url})
        self._send(text, best.url)
        if self.s.get("toast", True):
            try:
                notify.toast(title, plain, best.url, self.icon_path)
            except Exception:
                pass
        if mega and w.get("auto_open_on_mega", True) and best.url:
            notify.open_url(best.url)
        return True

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
        legs.append(back)
        best.extra["legs"] = legs
        if back.get("airline"):
            best.extra["leg_airlines"] = [legs[0].get("airline", "").split(",")[0].strip(),
                                          back["airline"].split(",")[0].strip()]
            if w.get("include_bag") and "base" in best.extra:
                fee, known = baggage.bag_total(best.extra["leg_airlines"], best.airline, 2, w["adults"],
                                               self.s.get("bag_fees") or baggage.DEFAULT_BAG_FEES)
                best.extra.update(bag=fee, bag_known=known)
                best.price = best.extra["base"] + fee

    # ------------------------------------------------------------------ modes
    def _check_fixed(self, w) -> str:
        t = today().isoformat()
        summaries = []
        pairs = [p for p in w.get("date_pairs", []) if p and p[0] and p[0] > t]
        if not pairs:
            return "확인할 날짜가 없어요 (모두 지났거나 비어 있음)"
        for dep, ret in ((p[0], p[1] if len(p) > 1 else "") for p in pairs):
            key = self._key(w, f"{dep}|{ret}")
            offers, insights, errors = self._collect(w, dep, ret)
            for e in errors:
                self._log(w["id"], "warn", f"{dep}~{ret} {e}")
            per = self._per_source_min(offers)
            for src, o in per.items():
                self.db.add_obs(w["id"], key, src, o.price, o.depart_date, o.return_date, o.url)
            best = self._best(offers)
            if not best:
                summaries.append(f"{dep}~{ret or '편도'}: 조건에 맞는 항공편 없음")
                continue
            hist = self.db.history(w["id"], key, "best")
            allmin = self.db.all_time_min(w["id"], key, "best")
            ins = insights if not w.get("include_bag") else None  # Google's price level is bag-less
            v = detector.evaluate(best.price, hist, allmin, w["deal_pct"], w["mega_pct"],
                                  w.get("target_price") or 0, ins)
            self.db.add_obs(w["id"], key, "best", best.price, best.depart_date, best.return_date, best.url, best.to_dict())
            fired = self._fire(w, key, v, best, per) if v.tier else False
            tag = f" [{detector.TIER_LABEL[v.tier]}{' 알림' if fired else ''}]" if v.tier else ""
            nd = f" (귀국 {best.return_date[5:]} {best.return_time[11:16]}, 다음날 새벽)" if best.extra.get('next_day_return') else ""
            summaries.append(f"{dep}~{ret or '편도'}: {fmt(best.price)} ({SOURCE_NAMES.get(best.source, best.source)}){nd}{tag}")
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
            per_day_best.setdefault(d, total)
        window_med = statistics.median(per_day_best.values())
        total, d, r = combos[0]
        key = self._key(w, "flex")
        # calendar fares are bag-less one-ways; trend tracking uses them as-is (same basis every day)
        hist = self.db.history(w["id"], key, "calendar")
        allmin = self.db.all_time_min(w["id"], key, "calendar")
        v = detector.evaluate(total, hist, allmin, w["deal_pct"], w["mega_pct"],
                              0, None, window_baseline=window_med)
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
            self.db.add_obs(w["id"], key, "best", rt.price, rt.depart_date, rt.return_date, rt.url, rt.to_dict())
            summary += f" · 왕복 확인 {fmt(rt.price)} ({SOURCE_NAMES.get(rt.source, rt.source)})"
        elif offers == [] and not errors and (hot or w.get("sources", {}).get("naver")):
            summary += " · 조건에 맞는 왕복 없음"
        if not hot:
            return summary

        extra = [f"편도 2장 조합가 {fmt(total)} (가는 편 {fmt(out[d]['price'])} + 오는 편 {fmt(back[r]['price'])}, 시간·수하물 조건 전)"]
        if rt:
            best = rt
        else:
            best = Offer(source="skyscanner", price=total, depart_date=d, return_date=r,
                         url=rt_url, agent="편도 2장 조합 (왕복 검색 링크)")
            if w.get("include_bag"):
                best.extra.update(base=total, bag=baggage.UNKNOWN_FEE * 2 * w["adults"], bag_known=False)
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
        fired = self._fire(w, key, v, best, per, extra)
        return summary + f" [{detector.TIER_LABEL[v.tier]}{' 알림' if fired else ''}]"

    # ------------------------------------------------------------------ public
    def check_watch(self, w: dict) -> str:
        self.on_event("start", {"watch_id": w["id"]})
        try:
            msg = self._check_flex(w) if w["mode"] == "flex" else self._check_fixed(w)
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
            self.on_event("done", {"watch_id": w["id"]})

    def check_sales(self) -> str:
        kws = self.s.get("sale_keywords") or []
        found = 0
        for page in self.s.get("sale_pages") or []:
            if not page.get("enabled", True):
                continue
            url = page["url"]
            try:
                lines = self.src.sale_lines(url, kws)
            except SourceError as e:
                self._log("__sales__", "warn", f"{page['name']}: {e}")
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
            body = "\n".join(f"• {html.escape(l)}" for l in new[:6])
            text = f"📣 새 특가 공지\n<b>{html.escape(page['name'])}</b>\n{body}"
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

    # ------------------------------------------------------------------ daily summary
    def _watch_line(self, w) -> tuple[str, str | None]:
        """One summary block for a watch + the URL of its current best."""
        now = time.time()
        src = "best"
        rows = [r for r in self.db.latest(w["id"], 400) if r["source"] == src
                and r["key"].endswith("|bag") == bool(w.get("include_bag"))]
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
            diff = " (어제와 같음)" if abs(dlt) < 1 else f" ({'▲' if dlt > 0 else '▼'}{abs(dlt):,.0f})"
        dates = f"{cur['depart']}~{cur['ret']}" if cur["ret"] else (cur["depart"] or "")
        low_txt = " · 30일 최저 갱신!" if cur["price"] <= low else f" · 30일 최저 {fmt(low)}"
        kind = " (편도 2장 합계, 조건 전)" if src == "calendar" else " 왕복"
        return (f"• <b>{html.escape(w['name'])}</b>\n   {fmt(cur['price'])}{kind}{diff} · {dates}{low_txt}{status}",
                cur.get("url"))

    def daily_summary(self) -> str:
        ws = [w for w in self.s.watches() if w.get("enabled")]
        lines = [f"☀️ <b>FAREHUNT 아침 요약</b> · {dt.date.today():%m/%d}"]
        for w in ws:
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
            lines.append(f"\n지난 24시간 특가 알림 {len(alerts)}건")
        if usage:
            lines.append("\n" + " · ".join(usage))
        text = "\n".join(lines)
        self._send(text)
        token, chat = self.s.get("telegram_token"), self.s.get("telegram_chat_id")
        for w in ws[:4]:
            series = chart.watch_series(self.db, w)
            if not series:
                continue
            img = chart.render(series, w["name"], chart.subtitle(w))
            try:
                notify.telegram_photo(token, chat, chart.to_png(img), w["name"])
            except Exception as e:
                self.db.log(None, "warn", f"그래프 전송 실패: {e}")
        self.db.log("__summary__", "ok", "아침 요약 전송")
        return text
