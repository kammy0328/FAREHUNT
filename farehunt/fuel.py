"""Fuel surcharge (유류할증료) for tickets bought in Korea.

Korean airlines set it once a month by *ticketing date* and announce next month's amount around the
middle of the month. If it goes up next month, buying before the month ends is cheaper by that much;
if it goes down, waiting until the 1st is. Source: Korean Air's monthly notice (one page per month).
A blocked or changed page is simply reported as unavailable - amounts can also be typed in Settings.
"""
from __future__ import annotations

import datetime as dt
import html as _html
import re

import requests

from .sources.base import UA

URL = "https://www.koreanair.com/contents/footer/customer-support/notice/{y}/{yymm}-infuel"
BANDS = {"short": r"~\s*499", "japan": r"500\s*~\s*999"}
SHORT_CODES = {"FUK"}                   # under 500 miles from Seoul; the rest of Japan is 500~999


class Unavailable(Exception):
    pass


def notice_url(month: dt.date) -> str:
    return URL.format(y=month.year, yymm=month.strftime("%y%m"))


def parse(text: str) -> dict:
    """{'short': (previous month, this month), 'japan': (...)} in won, one way."""
    t = re.sub(r"<[^>]+>", " ", text)
    t = re.sub(r"\s+", " ", _html.unescape(t))
    out = {}
    for name, band in BANDS.items():
        m = re.search(band + r"[^0-9]{0,400}?([\d,]{4,8})\s*원\s*([\d,]{4,8})\s*원", t)
        if m:
            a, b = (int(x.replace(",", "")) for x in m.groups())
            if 0 < a < 500000 and 0 < b < 500000:
                out[name] = (a, b)
    return out


def fetch(month: dt.date, timeout: int = 20) -> dict:
    """Amounts for tickets issued in `month` (and the month before). Raises Unavailable."""
    try:
        r = requests.get(notice_url(month), timeout=timeout, headers={"User-Agent": UA, "Accept-Language": "ko"})
    except requests.RequestException as e:
        raise Unavailable(f"연결 실패: {e}") from e
    if r.status_code == 404:
        raise Unavailable("아직 공지 전")
    if r.status_code >= 400:
        raise Unavailable(f"HTTP {r.status_code}")
    got = parse(r.text)
    if not got:
        raise Unavailable("공지에서 금액을 읽지 못했어요")
    return got


def band_for(dest: str) -> str:
    return "short" if (dest or "").upper() in SHORT_CODES else "japan"


def next_month(today: dt.date) -> dt.date:
    return (today.replace(day=1) + dt.timedelta(days=32)).replace(day=1)


def advice(info: dict | None, dest: str, round_trip: bool, today: dt.date | None = None) -> dict | None:
    """info: {'month': 'YYYY-MM' (the month the new amount applies to), 'short': [prev, new], 'japan': [...]}."""
    today = today or dt.date.today()
    if not info or not info.get("month"):
        return None
    pair = info.get(band_for(dest))
    if not pair:
        return None
    try:
        y, m = (int(x) for x in info["month"].split("-"))
    except ValueError:
        return None
    start = dt.date(y, m, 1)
    if today >= start:                       # already in effect: nothing to time any more
        return None
    cur, new = int(pair[0]), int(pair[1])
    per = (new - cur) * (2 if round_trip else 1)
    last = start - dt.timedelta(days=1)
    left = (last - today).days
    if abs(per) < 2000:
        return None
    if per > 0:
        text = (f"{m}월 1일 발권분부터 유류할증료 인상 (편도 {cur:,}원 → {new:,}원) · "
                f"{last.month}/{last.day}까지 사면 1인당 약 {per:,}원 아껴요")
    else:
        text = (f"{m}월 1일 발권분부터 유류할증료 인하 (편도 {cur:,}원 → {new:,}원) · "
                f"급하지 않으면 {m}/1 이후에 사면 1인당 약 {-per:,}원 싸져요")
    return {"up": per > 0, "per_person": per, "cur": cur, "new": new, "month": info["month"],
            "days_left": left, "text": text + " (대한항공 기준, 다른 항공사도 비슷하게 움직여요)"}
