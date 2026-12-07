"""Decide whether a price is a deal (특가) or a once-in-a-while deal (역대급)."""
from __future__ import annotations

import statistics
import time
from dataclasses import dataclass, field

TIER_RANK = {None: 0, "deal": 1, "mega": 2}
TIER_LABEL = {"deal": "특가", "mega": "역대급 특가"}


@dataclass
class Verdict:
    tier: str | None
    reasons: list[str] = field(default_factory=list)
    baseline: float | None = None
    drop_pct: float | None = None
    all_time_low: bool = False
    flag: str | None = None          # "error" (error fare suspected) / "drop" (sudden fall)


def daily_baseline(history: list[dict], min_days: int = 4) -> float | None:
    """Median of the per-day lowest price. history rows: {'price','ts'}."""
    by_day: dict[int, float] = {}
    for h in history:
        d = int(h["ts"] // 86400)
        by_day[d] = min(by_day.get(d, float("inf")), h["price"])
    if len(by_day) < min_days:
        return None
    return statistics.median(by_day.values())


def _fit(xs, ys):
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return my, 0.0
    b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    return my - b * mx, b


def expected_by_days_left(history: list[dict], depart: str, days_left_now: int, min_days: int = 6) -> float | None:
    """Fares usually climb as departure nears. Fit daily-low price against days-before-departure and
    predict what a normal price would be today, so a fare is judged against 'usual for this point'."""
    import datetime as _dt
    try:
        dep = _dt.date.fromisoformat(depart[:10])
    except (TypeError, ValueError):
        return None
    by_day: dict[int, float] = {}
    for h in history:
        dl = (dep - _dt.date.fromtimestamp(h["ts"])).days
        by_day[dl] = min(by_day.get(dl, float("inf")), h["price"])
    if len(by_day) < min_days or max(by_day) - min(by_day) < min_days:
        return None
    xs, ys = list(by_day), list(by_day.values())
    a, b = _fit(xs, ys)
    pred = a + b * days_left_now
    med = statistics.median(ys)
    return min(max(pred, med * 0.75), med * 1.3)


def buy_signal(daily: list[tuple], current: float, days_left: int | None) -> dict:
    """'지금 사세요 / 지켜봐도 돼요' from the recent daily lows. daily: [(date, price)] oldest first."""
    if len(daily) < 3:
        return {"label": "기록 쌓는 중", "level": "info", "reason": "며칠 더 확인하면 추세를 알려드려요"}
    recent = daily[-7:]
    xs = list(range(len(recent)))
    _, b = _fit(xs, [p for _, p in recent])
    mean = sum(p for _, p in recent) / len(recent)
    slope = b / mean * 100                      # % per check-day
    low = min(p for _, p in daily[-30:])
    dl = f"출발 {days_left}일 전 · " if days_left is not None else ""
    if current <= low * 1.02:
        return {"label": "지금이 최저 수준", "level": "good", "reason": f"{dl}최근 30일 최저가 근처예요"}
    if days_left is not None and days_left <= 21 and slope > 0.3:
        return {"label": "지금 사는 걸 추천", "level": "warn",
                "reason": f"{dl}하루 평균 {abs(b):,.0f}원 (+{slope:.1f}%)씩 오르는 중"}
    if slope < -0.3 and (days_left is None or days_left > 30):
        return {"label": "더 지켜봐도 돼요", "level": "info",
                "reason": f"{dl}하루 평균 {abs(b):,.0f}원 (-{-slope:.1f}%)씩 내리는 중"}
    if slope > 0.3:
        return {"label": "오르는 중", "level": "warn", "reason": f"{dl}하루 평균 {abs(b):,.0f}원 (+{slope:.1f}%)씩 오르는 중"}
    return {"label": "보합", "level": "info", "reason": f"{dl}큰 변화 없음"}


def evaluate(price: float, history: list[dict], all_time_min: float | None,
             deal_pct: float, mega_pct: float, target: float = 0,
             insights: dict | None = None, window_baseline: float | None = None,
             min_days: int = 4, expected: float | None = None, days_left: int | None = None,
             prior: list[dict] | None = None) -> Verdict:
    v = Verdict(tier=None)
    base = daily_baseline(history, min_days)
    base_src = "최근 30일 중앙값"
    if base is None and prior and len(prior) >= 5:          # first days: Google's own price record
        base, base_src = statistics.median(p["price"] for p in prior), "구글 가격 기록 중앙값"
    if expected:
        base, base_src = expected, f"출발 {days_left}일 전 예상가" if days_left is not None else "예상가"
    if base is None and window_baseline:
        base, base_src = window_baseline, "같은 기간 다른 날짜 중앙값"
    v.baseline = base
    v.all_time_low = all_time_min is None or price < all_time_min

    def bump(tier, reason):
        if TIER_RANK[tier] > TIER_RANK[v.tier]:
            v.tier = tier
        v.reasons.append(reason)

    if target and price <= target:
        bump("mega", f"목표가 {target:,.0f}원 이하")

    if base:
        drop = (1 - price / base) * 100
        v.drop_pct = drop
        if drop >= mega_pct and (v.all_time_low or base_src not in ("최근 30일 중앙값", "구글 가격 기록 중앙값")
                                 and not base_src.startswith("출발")):
            bump("mega", f"{base_src}({base:,.0f}원)보다 {base - price:,.0f}원 싸요 (-{drop:.0f}%)")
        elif drop >= deal_pct:
            bump("deal", f"{base_src}({base:,.0f}원)보다 {base - price:,.0f}원 싸요 (-{drop:.0f}%)")

    if insights:
        level = (insights.get("price_level") or "").lower()
        rng = insights.get("typical_price_range") or []
        low = rng[0] if len(rng) >= 1 and rng[0] else None
        if low and price <= low * (1 - mega_pct / 100 / 2):
            bump("mega", f"구글 기준 평소 최저선({low:,.0f}원)보다 훨씬 쌈")
        elif level == "low" and (low is None or price < low):
            bump("deal", "구글 가격 수준: 낮음")

    if v.tier and v.all_time_low and all_time_min is not None:
        v.reasons.append("감시 시작 이후 최저가")
    return v


def should_alert(last_alert: dict | None, tier: str, price: float,
                 realert_hours: float = 72, drop_needed: float = 0.03, now: float | None = None) -> bool:
    if not tier:
        return False
    if not last_alert:
        return True
    now = now or time.time()
    if TIER_RANK[tier] > TIER_RANK.get(last_alert.get("tier"), 0):
        return True
    last_price = last_alert.get("price") or 0
    if last_price and price <= last_price * (1 - drop_needed):
        return True
    return now - last_alert["ts"] >= realert_hours * 3600 and price <= last_price


# ---------------------------------------------------------------- anomalies
ERROR_RATIO = 0.55        # below 55% of the usual price -> likely an error fare / glitch worth grabbing
DROP_PCT = 18             # fell this much ...
DROP_HOURS = 48           # ... within this window -> sudden drop


def anomaly(price: float, history: list[dict], baseline: float | None, all_time_min: float | None,
            now: float | None = None) -> dict | None:
    """Error fare: far below the usual level (and below anything seen before).
    Sudden drop: a big fall against the prices of the last two days."""
    now = now or time.time()
    ref = baseline
    if ref is None and len(history) >= 3:
        ref = statistics.median(h["price"] for h in history)
    if ref and price <= ref * ERROR_RATIO and (all_time_min is None or price < all_time_min * 0.9):
        pct = (1 - price / ref) * 100
        return {"kind": "error", "pct": pct,
                "reason": f"평소보다 {ref - price:,.0f}원 (-{pct:.0f}%) 낮은 비정상 가격 (오류 운임 의심)"}
    recent = [h["price"] for h in history if now - h["ts"] <= DROP_HOURS * 3600]
    if len(recent) >= 1:
        prev = statistics.median(recent)
        pct = (1 - price / prev) * 100
        if pct >= DROP_PCT:
            return {"kind": "drop", "pct": pct,
                    "reason": f"{DROP_HOURS}시간 만에 {prev - price:,.0f}원 (-{pct:.0f}%) 급락"}
    return None


def apply_anomaly(v: Verdict, an: dict | None):
    if not an:
        return v
    v.flag = an["kind"]
    v.reasons.insert(0, an["reason"])
    want = "mega" if an["kind"] == "error" else "deal"
    if TIER_RANK[want] > TIER_RANK[v.tier]:
        v.tier = want
    return v


# ---------------------------------------------------------------- will it get cheaper?
def _prior_drop_prob(days_left: int | None) -> float:
    if days_left is None:
        return 0.35
    if days_left > 90:
        return 0.5
    if days_left > 60:
        return 0.42
    if days_left > 30:
        return 0.33
    if days_left > 14:
        return 0.22
    return 0.1


def drop_probability(rows: list[dict], current: float, days_left: int | None, daily: list[tuple] | None = None,
                     need: float = 0.03) -> dict:
    """Chance the price falls at least 3% more before departure.
    rows: past observations {'price','ts','depart'} of this watch. Where a past price at a similar
    point before departure was later beaten, that counts as a fall. With few such cases a general
    pattern (cheaper chances far from departure) is blended in, nudged by the current trend."""
    import datetime as _dt
    prior = _prior_drop_prob(days_left)
    hits = n = 0
    if days_left is not None and rows:
        by_key: dict[str, list] = {}
        for r in rows:
            if r.get("depart"):
                by_key.setdefault(r["depart"], []).append(r)
        for dep, rs in by_key.items():
            try:
                d = _dt.date.fromisoformat(dep[:10])
            except ValueError:
                continue
            rs.sort(key=lambda r: r["ts"])
            for i, r in enumerate(rs):
                dl = (d - _dt.date.fromtimestamp(r["ts"])).days
                if abs(dl - days_left) > 10:
                    continue
                later = [x["price"] for x in rs[i + 1:] if (x["ts"] - r["ts"]) >= 86400]
                if not later:
                    continue
                n += 1
                hits += min(later) <= r["price"] * (1 - need)
    w = min(n / 30, 0.8)
    p = prior * (1 - w) + (hits / n if n else 0) * w
    if daily and len(daily) >= 4:
        recent = daily[-7:]
        _, b = _fit(list(range(len(recent))), [x for _, x in recent])
        slope = b / (sum(x for _, x in recent) / len(recent)) * 100
        p += 0.08 if slope < -0.3 else (-0.08 if slope > 0.3 else 0)
        if current <= min(x for _, x in daily[-30:]) * 1.01:
            p -= 0.08
    p = min(max(p, 0.03), 0.9)
    basis = f"비슷한 시점 기록 {n}건" if n >= 10 else "일반적인 항공권 패턴"
    return {"p": round(p * 100), "basis": basis,
            "text": f"출발 전까지 더 내려갈 확률 약 {round(p * 100 / 5) * 5:.0f}%"}


# ---------------------------------------------------------------- weekday pattern
WEEKDAYS = "월화수목금토일"


def weekday_pattern(cal: dict, min_per_day: int = 2) -> dict | None:
    """cal: {date: {'price'}} one-way daily lows. Which departure weekday is cheapest/most expensive
    relative to the average."""
    import datetime as _dt
    by: dict[int, list] = {}
    for d, r in cal.items():
        try:
            wd = _dt.date.fromisoformat(d).weekday()
        except ValueError:
            continue
        if r.get("price"):
            by.setdefault(wd, []).append(r["price"])
    by = {k: v for k, v in by.items() if len(v) >= min_per_day}
    if len(by) < 5:
        return None
    avg = {k: statistics.median(v) for k, v in by.items()}
    mean = statistics.mean(avg.values())
    lo, hi = min(avg, key=avg.get), max(avg, key=avg.get)
    return {"cheap": WEEKDAYS[lo], "cheap_pct": (1 - avg[lo] / mean) * 100, "cheap_won": mean - avg[lo],
            "dear": WEEKDAYS[hi], "dear_pct": (avg[hi] / mean - 1) * 100,
            "avg": {WEEKDAYS[k]: v for k, v in sorted(avg.items())}}


def weekday_text(out_pat: dict | None, back_pat: dict | None) -> str | None:
    parts = []
    if out_pat and out_pat["cheap_pct"] >= 3:
        parts.append(f"가는 편은 {out_pat['cheap']}요일 출발이 평균보다 {out_pat['cheap_won']:,.0f}원 ({out_pat['cheap_pct']:.0f}%) 저렴")
    if back_pat and back_pat["cheap_pct"] >= 3:
        parts.append(f"오는 편은 {back_pat['cheap']}요일이 {back_pat['cheap_won']:,.0f}원 ({back_pat['cheap_pct']:.0f}%) 저렴")
    return " · ".join(parts) or None


# ---------------------------------------------------------------- one-glance verdict
GRADES = {
    5: ("지금 사세요", "good+"),
    4: ("싸요", "good"),
    3: ("보통", "info"),
    2: ("조금 비싸요", "warn"),
    1: ("비싸요", "bad"),
}


def price_grade(price: float, history: list[dict], all_time_min: float | None = None,
                expected: float | None = None, flag: str | None = None, drop_prob: dict | None = None,
                typical: list | None = None, prior: list[dict] | None = None) -> dict | None:
    """Turn everything we know into one verdict + a position on a cheap..expensive scale.
    history: {'price','ts'} rows of the same date pair / window (about 30 days).
    prior: Google's price history for the same dates, used while our own record is short."""
    days = len({int(h["ts"] // 86400) for h in history})
    from_google = False
    if days < 3 and prior and len(prior) >= 5:
        history = list(prior) + list(history)
        from_google = True
    prices = [h["price"] for h in history] + [price]
    ref = expected or daily_baseline(history, min_days=3)
    lo_hist = min(prices)
    hi_hist = max(prices)
    if ref is None and typical and len(typical) >= 2 and typical[0] and typical[1]:
        ref = (typical[0] + typical[1]) / 2
        lo_hist, hi_hist = min(lo_hist, typical[0]), max(hi_hist, typical[1])
    if ref is None:
        return {"grade": 0, "label": "판단 중", "level": "info", "pct": None, "pos": None,
                "reason": f"기록 {days}일치 · 3일 이상 쌓이면 판정해요"}
    pct = (price / ref - 1) * 100
    low = min(x for x in [all_time_min, lo_hist] if x)
    near_low = price <= low * 1.01
    if flag == "error" or pct <= -25 or (near_low and pct <= -12):
        g = 5
    elif pct <= -7 or (near_low and pct <= -3):
        g = 4
    elif pct < 7:
        g = 3
    elif pct < 18:
        g = 2
    else:
        g = 1
    p = (drop_prob or {}).get("p")
    if g == 3 and near_low and p is not None and p < 30:
        g = 4
    label, level = GRADES[g]
    if pct <= -1:
        reason = f"평소보다 {ref - price:,.0f}원 (-{-pct:.0f}%) 쌈"
    elif pct >= 1:
        reason = f"평소보다 {price - ref:,.0f}원 (+{pct:.0f}%) 비쌈"
    else:
        reason = "평소 수준"
    if near_low and len(history) >= 3:
        reason += " · 기록상 최저"
    if from_google:
        reason += " (구글 가격 기록 기준)"
    if g <= 2 and p is not None and p >= 30:
        reason += f" · 더 내려갈 확률 {p}%"
    return {"grade": g, "label": label, "level": level, "pct": pct, "pos": _grade_pos(pct, g),
            "ref": ref, "reason": reason}


# each verdict owns one fifth of the gauge, so the marker always sits on the verdict's colour;
# the usual price (0%) is the middle of the bar
_BANDS = {5: (-40, -25), 4: (-25, -7), 3: (-7, 7), 2: (7, 18), 1: (18, 40)}


def _grade_pos(pct: float, g: int) -> float:
    a, b = _BANDS[g]
    t = min(max((pct - a) / (b - a), 0.0), 1.0)
    band = 5 - g                                  # 0 (cheapest) .. 4 (most expensive)
    return round((band + (0.15 + 0.7 * t)) / 5, 3)


def grade_bar(grade: dict, width: int = 11) -> str:
    """Text gauge for Telegram: 싸다 ━━━●━━━━━━ 비싸다"""
    if not grade or grade.get("pos") is None:
        return ""
    i = round(grade["pos"] * (width - 1))
    return "싸다 " + "━" * i + "●" + "━" * (width - 1 - i) + " 비싸다"


GRADE_EMOJI = {5: "🟢", 4: "🟢", 3: "🟡", 2: "🟠", 1: "🔴", 0: "⚪"}


def suggest_target(history: list[dict], min_days: int = 5) -> dict | None:
    """A target price from this watch's own record: the 20th percentile of daily lows,
    rounded down to 5,000원. Hitting it means a better buy than 4 out of 5 days seen."""
    by_day: dict[int, float] = {}
    for h in history:
        d = int(h["ts"] // 86400)
        by_day[d] = min(by_day.get(d, h["price"]), h["price"])
    lows = sorted(by_day.values())
    if len(lows) < min_days:
        return None
    k = max(0, int(len(lows) * 0.2) - 1) if len(lows) >= 10 else 0
    v = int(lows[k] // 5000 * 5000)
    return {"price": v, "days": len(lows), "low": lows[0], "median": statistics.median(lows)}


def round_trip_grid(out: dict, back: dict, min_n: int, max_n: int, fixed_ret: dict | None = None) -> dict:
    """Cheapest round trip per departure date from two one-way calendars.
    -> {dep: {'price', 'ret', 'nights'}}"""
    import datetime as _dt
    res = {}
    for d, r in out.items():
        if not r.get("price"):
            continue
        d0 = _dt.date.fromisoformat(d)
        best = None
        for n in range(int(min_n), int(max_n) + 1):
            rr = (d0 + _dt.timedelta(days=n)).isoformat()
            b = back.get(rr)
            if b and b.get("price"):
                tot = r["price"] + b["price"]
                if best is None or tot < best["price"]:
                    best = {"price": tot, "ret": rr, "nights": n}
        if best:
            res[d] = best
    return res


# ---------------------------------------------------------------- were the verdicts right?
BUY_LABELS = {"지금이 최저 수준", "지금 사는 걸 추천"}
WAIT_LABELS = {"더 지켜봐도 돼요"}


def scorecard(rows: list[dict], horizon_days: int = 7, drop: float = 0.03, now: float | None = None) -> dict:
    """Grade past verdicts against what happened next.
    rows: {'key','price','ts','detail'} of one or more watches (detail = dict).
    A 'buy' verdict (지금 사세요/싸요 or a buy signal) is right if the price did not fall 3% or more within
    the next 7 days; a 'wait' verdict (비싸요/조금 비싸요 or 더 지켜봐도 돼요) is right if it did.
    One verdict per date pair per day counts, and only once 7 days have passed."""
    now = now or time.time()
    by_key: dict[str, list] = {}
    for r in rows:
        by_key.setdefault(f"{r.get('watch_id', '')}|{r['key']}", []).append(r)
    res = {"buy": [0, 0], "wait": [0, 0], "pending": 0}
    for rs in by_key.values():
        rs.sort(key=lambda r: r["ts"])
        seen_days = set()
        for i, r in enumerate(rs):
            d = r.get("detail") or {}
            g = (d.get("grade") or {}).get("grade")
            sig = (d.get("signal") or {}).get("label")
            kind = "buy" if (g is not None and g >= 4) or sig in BUY_LABELS else \
                ("wait" if (g is not None and 1 <= g <= 2) or sig in WAIT_LABELS else None)
            if not kind:
                continue
            day = int(r["ts"] // 86400)
            if (day, kind) in seen_days:
                continue
            seen_days.add((day, kind))
            if now - r["ts"] < horizon_days * 86400:
                res["pending"] += 1
                continue
            later = [x["price"] for x in rs[i + 1:] if r["ts"] < x["ts"] <= r["ts"] + horizon_days * 86400]
            if not later:
                continue
            fell = min(later) <= r["price"] * (1 - drop)
            res[kind][1] += 1
            res[kind][0] += (not fell) if kind == "buy" else fell
    return res


# ---------------------------------------------------------------- when do prices fall?
def drop_hours(rows: list[dict], fall: float = 0.03, max_gap_h: float = 24) -> dict:
    """Learn the hours of the week (local time) when this app saw prices fall.
    rows: observations sorted by (watch, key, source, ts). A fall between two checks counts toward
    every hour in between, so 45-minute patrols pin it down sharply and 12-hour checks only roughly."""
    w = [0.0] * 168
    events = 0
    prev = None
    for r in rows:
        k = (r["watch_id"], r["key"], r["source"])
        if prev and prev[0] == k and r["ts"] - prev[1] <= max_gap_h * 3600 and r["price"] <= prev[2] * (1 - fall):
            events += 1
            start, end = prev[1], r["ts"]
            buckets = []
            t = start - (start % 3600)                 # every clock hour the fall may have happened in
            while t < end:
                lt = time.localtime(t)
                buckets.append(lt.tm_wday * 24 + lt.tm_hour)
                t += 3600
            for b in buckets:
                w[b] += 1 / len(buckets)
        prev = (k, r["ts"], r["price"])
    hot = set()
    if events >= 8:
        mean = sum(w) / 168
        ranked = sorted(range(168), key=lambda i: w[i], reverse=True)
        hot = {i for i in ranked[:25] if w[i] >= mean * 2}
    return {"weights": w, "events": events, "hot": hot}


def hot_hours_text(info: dict) -> str | None:
    """'화 09~12시, 목 14~16시' from the hot hour set (consecutive hours merged)."""
    hot = sorted(info.get("hot") or [])
    if not hot:
        return None
    spans, start, last = [], hot[0], hot[0]
    for h in hot[1:] + [None]:
        if h is not None and h == last + 1 and h // 24 == start // 24:
            last = h
            continue
        spans.append((start, last))
        if h is not None:
            start = last = h
    spans.sort(key=lambda sp: -sum(info["weights"][i] for i in range(sp[0], sp[1] + 1)))
    return ", ".join(f"{WEEKDAYS[a // 24]} {a % 24:02d}~{b % 24 + 1:02d}시" for a, b in spans[:4])


# ---------------------------------------------------------------- buy-by date (구매 마지노선)
RISE_BINS = [(0, 6), (7, 13), (14, 20), (21, 27), (28, 41)]
REF_MIN_DAYS = 42           # prices this far out are the 'early' reference
RISE = 1.07                 # +7% over the early price counts as 'gone up'
PRIOR_LEAD = 21             # short-haul Korea/Japan: fares climb in the last ~3 weeks
PRIOR_LEAD_PEAK = 35        # holidays / peak season fill up earlier
WD = "월화수목금토일"


def rise_curve(rows: list[dict]) -> dict:
    """How much fares rise as departure nears, learned from every watch's record.
    rows: {'price','ts','depart','key','watch_id'}. Returns {(lo, hi): (median ratio, n)}."""
    import datetime as _dt
    groups: dict = {}
    for r in rows:
        if not r.get("depart"):
            continue
        try:
            dep = _dt.date.fromisoformat(str(r["depart"])[:10])
        except ValueError:
            continue
        dl = (dep - _dt.date.fromtimestamp(r["ts"])).days
        if dl < 0:
            continue
        g = groups.setdefault((r.get("watch_id"), r["key"], str(r["depart"])[:10]), {})
        g[dl] = min(g.get(dl, float("inf")), r["price"])
    ratios: dict = {b: [] for b in RISE_BINS}
    for g in groups.values():
        early = [p for d, p in g.items() if d >= REF_MIN_DAYS]
        if len(early) < 3:
            continue
        ref = statistics.median(early)
        for d, p in g.items():
            for b in RISE_BINS:
                if b[0] <= d <= b[1]:
                    ratios[b].append(p / ref)
    return {b: (statistics.median(v), len(v)) for b, v in ratios.items() if v}


def buy_deadline(curve: dict, depart: str, today=None, peak: bool = False) -> dict | None:
    """The last day to buy before fares usually start climbing."""
    import datetime as _dt
    try:
        dep = _dt.date.fromisoformat(depart[:10])
    except (TypeError, ValueError):
        return None
    today = today or _dt.date.today()
    lead, pct, basis = None, None, "일반적인 단거리 노선 경향"
    known = [b for b in RISE_BINS if curve.get(b, (0, 0))[1] >= 5]
    if len(known) >= 3 and known[0] == RISE_BINS[0]:
        basis = "감시 기록"
        for b in known:                                   # closest bin outward, while still 'risen'
            if curve[b][0] >= RISE:
                lead, pct = b[1] + 1, (curve[b][0] - 1) * 100
            else:
                break
        if lead is None:                                   # no rise in the record: last week still fine
            lead, pct = 7, (curve[RISE_BINS[0]][0] - 1) * 100
    if lead is None:
        lead = PRIOR_LEAD_PEAK if peak else PRIOR_LEAD
        pct = 15.0 if not peak else 25.0
    if peak and basis != "감시 기록":
        basis += " · 연휴/성수기"
    dl_date = dep - _dt.timedelta(days=lead)
    until = (dl_date - today).days
    md = f"{dl_date.month}/{dl_date.day}({WD[dl_date.weekday()]})"
    rise = f"평균 +{pct:.0f}%" if pct and pct > 0 else "크게 오르지 않음"
    if until > 0:
        text = f"{md}까지 사세요 · 출발 {lead}일 전부터 {rise} ({basis})"
    elif until == 0:
        text = f"오늘이 마지노선 · 출발 {lead}일 전부터 {rise} ({basis})"
    else:
        text = f"마지노선 {md} 지남 · 지금부터는 오를 가능성이 커요 ({basis})"
    return {"date": dl_date.isoformat(), "lead": lead, "days_until": until, "pct": pct, "basis": basis,
            "label": f"마지노선 {md}" if until >= 0 else "마지노선 지남", "text": text}


# ---------------------------------------------------------------- fare buckets selling out (특가석 매진)
STEP_PCT, STEP_WON = 0.05, 7000


def bucket_steps(series: list[tuple[float, float]], days: int = 14, now: float | None = None) -> dict | None:
    """One flight's price over time [(ts, price)]. Airlines sell a flight in fare 'buckets': when the cheap
    bucket is sold, the same flight jumps a step and rarely comes back. Count such steps (rises that held)."""
    now = now or time.time()
    s = sorted((t, p) for t, p in series if now - t <= days * 86400)
    if len(s) < 2:
        return None
    steps, added, last_ts, last_up = 0, 0.0, None, 0.0
    for i in range(1, len(s)):
        prev, cur = s[i - 1][1], s[i][1]
        if cur - prev >= max(STEP_WON, prev * STEP_PCT):
            held = all(p >= cur - max(STEP_WON, prev * STEP_PCT) / 2 for _, p in s[i:])
            if held:
                steps += 1
                added += cur - prev
                last_ts, last_up = s[i][0], cur - prev
    if not steps:
        return None
    return {"steps": steps, "added": added, "last_ts": last_ts, "last_up": last_up,
            "first": s[0][1], "now": s[-1][1]}


def ratio_at(curve: dict, days_left: int, peak: bool = False) -> float:
    """Typical price relative to the early (6+ weeks out) price, this many days before departure."""
    known = [b for b in RISE_BINS if curve.get(b, (0, 0))[1] >= 5]
    if len(known) >= 3 and known[0] == RISE_BINS[0]:
        for b in RISE_BINS:
            if b[0] <= days_left <= b[1] and b in curve:
                return curve[b][0]
        return 1.0
    lead = PRIOR_LEAD_PEAK if peak else PRIOR_LEAD
    top = 1.25 if peak else 1.15
    if days_left >= lead:
        return 1.0
    return 1.0 + (top - 1.0) * (1 - days_left / lead)


def forecast(daily: list[tuple], depart: str, curve: dict, peak: bool = False, days: int = 14,
             today=None) -> list[tuple]:
    """Expected daily price for the next `days` days (until departure) with a likely range.
    daily: [(date, price)] oldest first. Returns [(date, mid, low, high)], starting with today's point."""
    import datetime as _dt
    if len(daily) < 2 or not depart:
        return []
    try:
        dep = _dt.date.fromisoformat(depart[:10])
    except ValueError:
        return []
    today = today or _dt.date.today()
    last_d, last_p = daily[-1]
    dl_now = (dep - today).days
    if dl_now <= 0:
        return []
    r_now = ratio_at(curve, dl_now, peak) or 1.0
    chg = [abs(b[1] / a[1] - 1) for a, b in zip(daily[-15:], daily[-14:]) if a[1]]
    vol = statistics.median(chg) if chg else 0.02
    vol = min(max(vol, 0.01), 0.08)
    out = [(today, last_p, last_p, last_p)]
    for k in range(1, min(days, dl_now) + 1):
        d = today + _dt.timedelta(days=k)
        mid = last_p * ratio_at(curve, dl_now - k, peak) / r_now
        spread = mid * vol * (k ** 0.5)
        out.append((d, mid, max(mid - spread, mid * 0.75), mid + spread))
    return out
