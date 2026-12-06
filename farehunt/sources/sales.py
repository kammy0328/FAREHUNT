"""Watch airline / OTA sale pages for new sale announcements (keyword lines that weren't there before)."""
from __future__ import annotations

import hashlib
import html
import re

import requests

from .base import UA, SourceError

TAG_RE = re.compile(r"<(script|style|noscript)[^>]*>.*?</\1>", re.S | re.I)
BREAK_RE = re.compile(r"<(br|/p|/div|/li|/h\d|/a|/span|/td|/tr)[^>]*>", re.I)
ANY_TAG_RE = re.compile(r"<[^>]+>")
SPACE_RE = re.compile(r"[ \t ]+")


def page_lines(raw_html: str) -> list[str]:
    t = TAG_RE.sub(" ", raw_html)
    t = BREAK_RE.sub("\n", t)
    t = ANY_TAG_RE.sub(" ", t)
    t = html.unescape(t)
    lines = []
    for ln in t.split("\n"):
        ln = SPACE_RE.sub(" ", ln).strip()
        if ln:
            lines.append(ln)
    return lines


def sale_lines(lines, keywords) -> list[str]:
    seen, out = set(), []
    for ln in lines:
        if not (4 <= len(ln) <= 140):
            continue
        if any(k in ln for k in keywords) and ln not in seen:
            seen.add(ln)
            out.append(ln)
    return out


def line_hash(s: str) -> str:
    return hashlib.sha1(s.encode("utf-8")).hexdigest()[:16]


def fetch_sale_lines(url, keywords, timeout=30) -> list[str]:
    try:
        r = requests.get(url, headers={"User-Agent": UA, "Accept-Language": "ko-KR,ko;q=0.9"}, timeout=timeout)
    except requests.RequestException as e:
        raise SourceError(f"페이지 연결 실패: {e}") from e
    if r.status_code >= 400:
        raise SourceError(f"HTTP {r.status_code}")
    r.encoding = r.apparent_encoding or r.encoding
    return sale_lines(page_lines(r.text), keywords)
