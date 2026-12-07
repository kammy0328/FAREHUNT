"""Cloud patrol: runs on GitHub Actions every 30 minutes, so deals are caught while the PC is off.

Free only: deal communities + Naver (headless Chrome). No Apify / SerpApi keys are needed or used.
Configuration comes from repository secrets (nothing personal is stored in the public repo):
  PATROL_CONFIG    JSON copied from the app (Settings -> 클라우드 순찰 -> 설정값 복사)
  TELEGRAM_TOKEN   bot token
  TELEGRAM_CHAT_ID chat id
State (seen posts, recent prices) is kept between runs with the Actions cache in .patrol_state.json.
"""
from __future__ import annotations

import datetime as dt
import html
import json
import os
import statistics
import sys
import time

from . import baggage, detector, feeds, notify
from .sources import naver
from .sources.base import SourceError, passes_time_filter

STATE = os.environ.get("PATROL_STATE", ".patrol_state.json")
DROP_RATIO = 0.85          # 15% under the recent median -> alert
FLEX_DATES_PER_RUN = 2


def fmt(p):
    return f"{p:,.0f}원"


def load_state() -> dict:
    try:
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(st: dict):
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False)


def send(text, url=None, button="열기"):
    tok, chat = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not tok or not chat:
        print("telegram not configured:", text[:120])
        return
    try:
        notify.telegram_send(tok, chat, "☁️ <i>클라우드 순찰</i>\n" + text, url, button)
    except Exception as e:  # noqa: BLE001
        print("telegram failed:", e)


def check_feeds(cfg, st):
    seen = st.setdefault("feeds", {})
    watches = cfg.get("watches", [])
    for fd in cfg.get("feeds") or feeds.DEFAULT_FEEDS:
        if not fd.get("enabled", True):
            continue
        try:
            items = feeds.fetch(fd["url"])
        except SourceError as e:
            print("feed", fd["name"], e)
            continue
        ids = [feeds.item_id(i) for i in items]
        known = set(seen.get(fd["url"], []))
        if known:
            for iid, it in zip(ids, items):
                if iid in known:
                    continue
                hits = feeds.match(it["title"], watches)
                reg = None if hits else feeds.match_origin(it["title"], cfg.get("explore_regions") or ("KR", "JP"))
                if hits or reg:
                    head = "🚨 <b>에러페어 제보</b>" if feeds.is_urgent(it["title"]) else (
                        "🛰 <b>커뮤니티 특가 포착</b>" if hits else f"🌏 <b>{'한국' if reg == 'KR' else '일본'} 출발 특가 제보</b>")
                    send(f"{head} · {html.escape(fd['name'])}\n{html.escape(it['title'])}"
                         + ("\n\n관련: " + ", ".join(html.escape(w["name"]) for w in hits) if hits else ""),
                         it.get("link"), "글 열기")
        seen[fd["url"]] = list(dict.fromkeys(ids + list(known)))[:300]


def _dates(w, st, today):
    if w["mode"] == "fixed":
        return [(p[0], p[1] if len(p) > 1 else "") for p in w.get("date_pairs", []) if p and p[0] > today]
    # always-on: rotate through the window a few dates per run (Naver is slow; this keeps runs short)
    days = int(w.get("flex_days_ahead", 90))
    nights = (int(w.get("flex_trip_min", 3)) + int(w.get("flex_trip_max", 6))) // 2
    i = st.setdefault("rot", {}).get(w["id"], 0)
    out = []
    for k in range(FLEX_DATES_PER_RUN):
        d = dt.date.fromisoformat(today) + dt.timedelta(days=1 + (i + k * 7) % max(days - nights, 1))
        out.append((d.isoformat(), (d + dt.timedelta(days=nights)).isoformat()))
    st["rot"][w["id"]] = (i + 1) % max(days, 1)
    return out


def check_prices(cfg, st):
    prices = st.setdefault("prices", {})
    alerted = st.setdefault("alerted", {})
    today = dt.date.today().isoformat()
    now = time.time()
    for w in cfg.get("watches", []):
        if not w.get("enabled", True):
            continue
        for dep, ret in _dates(w, st, today):
            try:
                offers = naver.search(w["origin"], w["destination"], dep, ret, 1)
            except SourceError as e:
                print("naver", w["name"], dep, e)
                continue
            offers = [o for o in offers if passes_time_filter(o, w.get("outbound_hours"), w.get("return_hours"))]
            if w.get("nonstop_only"):
                offers = [o for o in offers if not o.stops]
            if not offers:
                continue
            if w.get("include_bag"):
                for o in offers:
                    fee, _ = baggage.bag_total(o.extra.get("leg_airlines", []), o.airline, 2 if ret else 1, 1,
                                               baggage.DEFAULT_BAG_FEES, [w.get("origin", ""), w.get("destination", "")])
                    o.price += fee
            best = min(offers, key=lambda o: o.price)
            key = f"{w['id']}|{dep}|{ret}"
            hist = [h for h in prices.get(key, []) if now - h["ts"] < 30 * 86400]
            hist_d = [{"price": h["price"], "ts": h["ts"]} for h in hist]
            print(w["name"], dep, ret, best.price, "history", len(hist))
            if len(hist) >= 3:
                med = statistics.median(h["price"] for h in hist)
                an = detector.anomaly(best.price, hist_d, med, min(h["price"] for h in hist))
                last = alerted.get(key)
                fresh = not last or best.price <= last * 0.97 or now - alerted.get(key + "|ts", 0) > 72 * 3600
                if (best.price <= med * DROP_RATIO or an) and fresh:
                    pct = (1 - best.price / med) * 100
                    head = "🚨 <b>오류 운임 의심</b>" if an and an["kind"] == "error" else "📉 <b>급락 포착</b>"
                    legs = best.extra.get("legs") or []
                    fl = " / ".join(f"{l.get('airline', '')} {(l.get('dep') or '')[11:16]}" for l in legs)
                    send(f"{head} · {html.escape(w['name'])}\n💰 <b>{fmt(best.price)}</b> (최근 중앙값보다 {med - best.price:,.0f}원 -{pct:.0f}% 쌈)\n"
                         f"📅 {dep} ~ {ret or '편도'}\n✈️ {html.escape(fl)}\n"
                         f"PC 앱이 켜져 있으면 전체 사이트로 다시 확인해요", best.url, "네이버에서 예약")
                    alerted[key] = best.price
                    alerted[key + "|ts"] = now
            hist.append({"price": best.price, "ts": now})
            prices[key] = hist[-60:]


def main():
    raw = os.environ.get("PATROL_CONFIG", "").strip()
    if not raw:
        print("PATROL_CONFIG secret is not set; nothing to do")
        return 0
    cfg = json.loads(raw)
    st = load_state()
    try:
        check_feeds(cfg, st)
        check_prices(cfg, st)
    finally:
        naver.close_browser()
        save_state(st)
    return 0


if __name__ == "__main__":
    sys.exit(main())
