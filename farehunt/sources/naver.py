"""Naver Flights (flight.naver.com) via headless Microsoft Edge. BETA.

Naver has no public API, so this opens the results page in a hidden Edge window and reads
the lowest price shown. Covers Korean OTAs (인터파크, 마이리얼트립, 하나투어 ...).
If the page layout changes or a bot check appears, it fails softly and the other sources keep working.
"""
from __future__ import annotations

import re
import time

from .base import Offer, SourceError

KOREAN_AIRPORTS = {"SEL", "ICN", "GMP", "PUS", "CJU", "TAE", "CJJ", "KWJ", "RSU", "USN", "MWX", "YNY", "KUV", "WJU", "HIN", "KPO"}
PRICE_RE = re.compile(r"(\d{1,3}(?:,\d{3})+)\s*원")


def build_url(origin, dest, depart, ret="", adults=1):
    o, d = origin.upper(), dest.upper()
    kind = "domestic" if o in KOREAN_AIRPORTS and d in KOREAN_AIRPORTS else "international"
    seg = f"{o}-{d}-{depart.replace('-', '')}"
    if ret:
        seg += f"/{d}-{o}-{ret.replace('-', '')}"
    return f"https://flight.naver.com/flights/{kind}/{seg}?adult={int(adults)}&fareType=Y"


def extract_min_price(texts, floor=10000):
    prices = []
    for t in texts:
        for m in PRICE_RE.finditer(t or ""):
            v = int(m.group(1).replace(",", ""))
            if v >= floor:
                prices.append(v)
    return min(prices) if prices else None


def search(origin, dest, depart, ret="", adults=1, wait=45):
    try:
        from selenium import webdriver
        from selenium.webdriver.common.by import By
        from selenium.webdriver.edge.options import Options
    except ImportError as e:
        raise SourceError("selenium이 설치되어 있지 않아요") from e

    url = build_url(origin, dest, depart, ret, adults)
    opts = Options()
    opts.add_argument("--headless=new")
    opts.add_argument("--window-size=1400,1000")
    opts.add_argument("--disable-gpu")
    opts.add_argument("--lang=ko-KR")
    try:
        driver = webdriver.Edge(options=opts)
    except Exception as e:  # driver download / Edge missing
        raise SourceError(f"Edge 실행 실패: {e}") from e
    try:
        driver.get(url)
        best, stable, last = None, 0, None
        deadline = time.time() + wait
        while time.time() < deadline:
            time.sleep(3)
            els = driver.find_elements(By.CSS_SELECTOR, "[class*='price'], [class*='Price'], [class*='fare']")
            texts = [e.text for e in els[:400]]
            p = extract_min_price(texts)
            if p is None:
                p = extract_min_price([driver.find_element(By.TAG_NAME, "body").text])
            if p is not None:
                stable = stable + 1 if p == last else 0
                last = best = p
                if stable >= 2:  # same lowest price on 3 polls in a row -> results finished loading
                    break
        body = driver.find_element(By.TAG_NAME, "body").text
        if best is None:
            if "자동입력" in body or "captcha" in body.lower():
                raise SourceError("네이버 봇 확인 화면이 떠서 건너뛰었어요")
            raise SourceError("네이버 결과에서 가격을 찾지 못했어요 (화면 구조 변경 가능)")
        return [Offer(source="naver", price=float(best), depart_date=depart, return_date=ret or "",
                      url=url, agent="네이버 항공권")]
    finally:
        try:
            driver.quit()
        except Exception:
            pass
