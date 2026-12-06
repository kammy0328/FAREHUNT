"""Runs one check of a watch (or the sale pages) and fires alerts."""
from __future__ import annotations

import datetime as dt
import html
import statistics
import time
import traceback
from typing import Callable

from . import detector, notify
from .config import SKY_RESULTS_PER_SEARCH, Settings
from .db import DB
from .sources import google, naver, sales, skyscanner
from .sources.base import Offer, SourceError, passes_time_filter


def fmt(p) -> str:
    return f"{p:,.0f}원" if p is not None else "-"


def today() -> dt.date:
    return dt.date.today()


class Sources:
    """Thin wrapper so tests can swap in fakes."""

    def __init__(self, settings: Settings):
        self.s = settings

    def google(self, w, dep, ret):
        return google.search(self.s.get("serpapi_key"), w["origin"], w["destination"], dep, ret,
                             w["adults"], w["nonstop_only"], w["outbound_after_hour"],
                             w["return_after_hour"], self.s.get("currency"))

    def skyscanner(self, w, dep, ret, max_results=SKY_RESULTS_PER_SEARCH):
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


class Engine:
    def __init__(self, settings: Settings, db: DB, sources: Sources | None = None,
                 on_event: Callable[[str, dict], None] | None = None, icon_path: str | None = None):
        self.s = settings
        self.db = db
        self.src = sources or Sources(settings)
        self.on_event = on_event or (lambda kind, data: None)
        self.icon_path = icon_path

    # ------------------------------------------------------------------ helpers
    def _log(self, wid, level, msg):
        self.db.log(wid, level, msg)
        self.on_event("log", {"watch_id": wid, "level": level, "message": msg})

    def _collect(self, w, dep, ret) -> tuple[list[Offer], dict, list[str]]:
        offers, insights, errors = [], {}, []
        srcs = w.get("sources", {})
        if srcs.get("google"):
            try:
                o, insights = self.src.google(w, dep, ret)
                offers += o
            except SourceError as e:
                errors.append(f"구글: {e}")
        if srcs.get("skyscanner"):
            try:
                o = self.src.skyscanner(w, dep, ret)
                o = [x for x in o if passes_time_filter(x, w["outbound_after_hour"], w["return_after_hour"])]
                if w["nonstop_only"]:
                    o = [x for x in o if not x.stops]
                offers += o
            except SourceError as e:
                errors.append(f"스카이스캐너: {e}")
        if srcs.get("naver"):
            try:
                o = self.src.naver(w, dep, ret)
                if w["outbound_after_hour"] is not None or w["return_after_hour"] is not None or w["nonstop_only"]:
                    for x in o:
                        x.extra["unfiltered"] = True
                offers += o
            except SourceError as e:
                errors.append(f"네이버: {e}")
        return offers, insights, errors

    @staticmethod
    def _best(offers: list[Offer]) -> Offer | None:
        usable = [o for o in offers if not o.extra.get("unfiltered")]
        return min(usable, key=lambda o: o.price, default=None)

    @staticmethod
    def _per_source_min(offers):
        out = {}
        for o in offers:
            if o.source not in out or o.price < out[o.source].price:
                out[o.source] = o
        return out

    # ------------------------------------------------------------------ alerts
    def _fire(self, w, key, verdict: detector.Verdict, best: Offer, compare: dict[str, Offer],
              extra_lines: list[str] | None = None):
        last = self.db.last_alert(w["id"], key)
        if not detector.should_alert(last, verdict.tier, best.price, now=time.time()):
            return False
        mega = verdict.tier == "mega"
        head = "🔥 역대급 특가" if mega else "💸 특가"
        dates = best.depart_date + (f" ~ {best.return_date}" if best.return_date else " (편도)")
        lines = [
            f"{head}",
            f"<b>{html.escape(w['name'])}</b>",
            f"{w['origin']} → {w['destination']} · {dates} · 성인 {w['adults']}",
            f"<b>{fmt(best.price)}</b>" + (f"  (기준 {fmt(verdict.baseline)})" if verdict.baseline else ""),
            "근거: " + ", ".join(verdict.reasons),
        ]
        info = " · ".join(x for x in [best.agent and f"판매처 {best.agent}", best.airline and f"항공사 {best.airline}"] if x)
        if info:
            lines.append(html.escape(info))
        if best.depart_time:
            t = f"출발 {best.depart_time.replace('T', ' ')[:16]}"
            if best.return_time:
                t += f" / 귀국 {best.return_time.replace('T', ' ')[:16]}"
            lines.append(t)
        names = {"google": "구글", "skyscanner": "스카이스캐너", "naver": "네이버"}
        if len(compare) > 1:
            lines.append("비교: " + " / ".join(
                f"{names.get(k, k)} {fmt(v.price)}" + ("*" if v.extra.get("unfiltered") else "")
                for k, v in compare.items()))
            if any(v.extra.get("unfiltered") for v in compare.values()):
                lines.append("* 시간·직항 조건 미적용 가격")
        lines += extra_lines or []
        text = "\n".join(lines)
        title = f"{'역대급 특가' if mega else '특가'} {fmt(best.price)} · {w['name']}"
        plain = f"{w['origin']}→{w['destination']} {dates}\n" + ", ".join(verdict.reasons)

        self.db.add_alert(w["id"], key, verdict.tier, best.price, title, text, best.url)
        self.on_event("alert", {"watch_id": w["id"], "tier": verdict.tier, "title": title, "url": best.url})
        try:
            notify.telegram_send(self.s.get("telegram_token"), self.s.get("telegram_chat_id"), text, best.url)
        except Exception as e:
            self._log(w["id"], "warn", f"텔레그램 전송 실패: {e}")
        if self.s.get("toast", True):
            try:
                notify.toast(title, plain, best.url, self.icon_path)
            except Exception:
                pass
        if mega and w.get("auto_open_on_mega", True) and best.url:
            notify.open_url(best.url)
        return True

    # ------------------------------------------------------------------ modes
    def _check_fixed(self, w) -> str:
        t = today().isoformat()
        summaries = []
        pairs = [p for p in w.get("date_pairs", []) if p and p[0] and p[0] > t]
        if not pairs:
            return "확인할 날짜가 없어요 (모두 지났거나 비어 있음)"
        for dep, ret in ((p[0], p[1] if len(p) > 1 else "") for p in pairs):
            key = f"{dep}|{ret}"
            offers, insights, errors = self._collect(w, dep, ret)
            for e in errors:
                self._log(w["id"], "warn", f"{key} {e}")
            per = self._per_source_min(offers)
            for src, o in per.items():
                self.db.add_obs(w["id"], key, src, o.price, dep, ret, o.url)
            best = self._best(offers)
            if not best:
                summaries.append(f"{dep}~{ret or '편도'}: 결과 없음")
                continue
            hist = self.db.history(w["id"], key, "best")
            allmin = self.db.all_time_min(w["id"], key, "best")
            v = detector.evaluate(best.price, hist, allmin, w["deal_pct"], w["mega_pct"],
                                  w.get("target_price") or 0, insights)
            self.db.add_obs(w["id"], key, "best", best.price, dep, ret, best.url, best.to_dict())
            fired = self._fire(w, key, v, best, per) if v.tier else False
            tag = f" [{detector.TIER_LABEL[v.tier]}{' 알림' if fired else ''}]" if v.tier else ""
            summaries.append(f"{dep}~{ret or '편도'}: {fmt(best.price)} ({best.source}){tag}")
        return " | ".join(summaries)

    def _check_flex(self, w) -> str:
        start = today() + dt.timedelta(days=1)
        end = today() + dt.timedelta(days=int(w["flex_days_ahead"]))
        tmin, tmax = int(w["flex_trip_min"]), int(w["flex_trip_max"])
        if not w.get("sources", {}).get("skyscanner"):
            return "상시 감시는 스카이스캐너 소스가 켜져 있어야 해요"
        reset = not self.db.calendar(w["id"], "out")
        for direction, o, d in (("out", w["origin"], w["destination"]), ("back", w["destination"], w["origin"])):
            back_end = end + dt.timedelta(days=tmax) if direction == "back" else end
            rows = self.src.calendar(w, o, d, start.isoformat(), back_end.isoformat(),
                                     f"fh-{w['id']}-{direction}", reset)
            for r in rows:
                self.db.upsert_calendar(w["id"], direction, r["date"], r["price"], r.get("url"))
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
        key = "flex"
        hist = self.db.history(w["id"], key, "best")
        allmin = self.db.all_time_min(w["id"], key, "best")
        v = detector.evaluate(total, hist, allmin, w["deal_pct"], w["mega_pct"],
                              w.get("target_price") or 0, None, window_baseline=window_med)
        self.db.add_obs(w["id"], key, "best", total, d, r, out[d].get("url"))
        summary = f"최저 조합 {d}~{r} {fmt(total)} (기간 중앙값 {fmt(window_med)})"
        if not v.tier:
            return summary

        # confirm with a real round-trip search for those dates (applies time/nonstop filters)
        cal_offer = Offer(source="skyscanner", price=total, depart_date=d, return_date=r,
                          url=out[d].get("url") or "", agent="편도 2장 조합")
        offers, insights, errors = self._collect(w, d, r)
        for e in errors:
            self._log(w["id"], "warn", f"확인 검색 {e}")
        per = self._per_source_min(offers)
        rt = self._best(offers)
        extra = [f"편도 2장 조합가 {fmt(total)} (가는 편 {fmt(out[d]['price'])} + 오는 편 {fmt(back[r]['price'])})"]
        if rt and rt.price <= total * 1.05:
            best = rt
        else:
            best = cal_offer
            if back[r].get("url"):
                extra.append(f"오는 편 검색: {back[r]['url']}")
            if rt:
                extra.append(f"왕복 실검색 최저 {fmt(rt.price)} (조건 적용)")
            elif w["outbound_after_hour"] is not None or w["return_after_hour"] is not None:
                extra.append("시간 조건에 맞는 왕복은 못 찾았어요")
        fired = self._fire(w, key, v, best, per, extra)
        return summary + f" [{detector.TIER_LABEL[v.tier]}{' 알림' if fired else ''}]"

    # ------------------------------------------------------------------ public
    def check_watch(self, w: dict) -> str:
        self.on_event("start", {"watch_id": w["id"]})
        try:
            msg = self._check_flex(w) if w["mode"] == "flex" else self._check_fixed(w)
            self._log(w["id"], "ok", msg)
            return msg
        except SourceError as e:
            self._log(w["id"], "error", str(e))
            return str(e)
        except Exception as e:
            self._log(w["id"], "error", f"오류: {e}\n{traceback.format_exc(limit=3)}")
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
            try:
                notify.telegram_send(self.s.get("telegram_token"), self.s.get("telegram_chat_id"), text, url,
                                     button="공지 페이지 열기")
            except Exception as e:
                self._log("__sales__", "warn", f"텔레그램 전송 실패: {e}")
            if self.s.get("toast", True):
                try:
                    notify.toast(title, "\n".join(new[:3]), url, self.icon_path)
                except Exception:
                    pass
        msg = f"특가 페이지 확인 완료, 새 공지 {found}건"
        self._log("__sales__", "ok", msg)
        return msg
