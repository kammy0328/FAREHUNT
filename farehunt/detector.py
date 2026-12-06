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
        return {"label": "지금 사는 걸 추천", "level": "warn", "reason": f"{dl}하루 평균 {slope:.1f}%씩 오르는 중"}
    if slope < -0.3 and (days_left is None or days_left > 30):
        return {"label": "더 지켜봐도 돼요", "level": "info", "reason": f"{dl}하루 평균 {-slope:.1f}%씩 내리는 중"}
    if slope > 0.3:
        return {"label": "오르는 중", "level": "warn", "reason": f"{dl}하루 평균 {slope:.1f}%씩 오르는 중"}
    return {"label": "보합", "level": "info", "reason": f"{dl}큰 변화 없음"}


def evaluate(price: float, history: list[dict], all_time_min: float | None,
             deal_pct: float, mega_pct: float, target: float = 0,
             insights: dict | None = None, window_baseline: float | None = None,
             min_days: int = 4, expected: float | None = None, days_left: int | None = None) -> Verdict:
    v = Verdict(tier=None)
    base = daily_baseline(history, min_days)
    base_src = "최근 30일 중앙값"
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
        if drop >= mega_pct and (v.all_time_low or base_src not in ("최근 30일 중앙값",) and not base_src.startswith("출발")):
            bump("mega", f"{base_src} 대비 -{drop:.0f}%")
        elif drop >= deal_pct:
            bump("deal", f"{base_src} 대비 -{drop:.0f}%")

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
