"""Tiny dark-theme line chart rendered with Pillow (used in the app and in Telegram summaries)."""
from __future__ import annotations

import datetime as dt
import io
import os

from PIL import Image, ImageDraw, ImageFont

BG = (11, 12, 15)
GRID = (34, 37, 44)
TEXT = (236, 238, 242)
MUTED = (107, 114, 128)
COLORS = [(255, 106, 61), (125, 160, 230), (52, 211, 153), (251, 191, 36), (190, 140, 255), (255, 120, 170)]

_FONT_CANDIDATES = [
    r"C:\Windows\Fonts\malgun.ttf",
    r"C:\Windows\Fonts\malgunbd.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/System/Library/Fonts/AppleSDGothicNeo.ttc",
]


_JA_FONTS = [r"C:\Windows\Fonts\YuGothM.ttc", r"C:\Windows\Fonts\meiryo.ttc",
             "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"]


def _font(size, ja=False):
    try:
        from . import fonts
        own = fonts.file(False)
        if own:
            return ImageFont.truetype(own, size)
    except Exception:  # noqa: BLE001
        pass
    for p in (_JA_FONTS if ja else []) + _FONT_CANDIDATES:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except OSError:
                continue
    return ImageFont.load_default()


def daily_min(rows: list[dict]) -> list[tuple[dt.date, float]]:
    """rows: {'price','ts'} -> [(date, min price)] sorted."""
    by = {}
    for r in rows:
        d = dt.date.fromtimestamp(r["ts"])
        by[d] = min(by.get(d, float("inf")), r["price"])
    return sorted(by.items())


def render(series: dict[str, list[tuple[dt.date, float]]], title: str = "", subtitle: str = "",
           size=(960, 440), scale=2, compact=False, bg=BG, tr=None,
           forecast: dict[str, list[tuple]] | None = None) -> Image.Image:
    """forecast: {series name: [(date, mid, low, high)]} drawn as a faint band + dashed line after the data."""
    """tr: optional translator for on-screen text (the app's Japanese mode). Telegram images stay Korean."""
    ja = tr is not None
    t = tr or (lambda x: x)
    title, subtitle = t(title), t(subtitle)
    series = {t(k): v for k, v in series.items()}
    W, H = size[0] * scale, size[1] * scale
    img = Image.new("RGB", (W, H), bg)
    d = ImageDraw.Draw(img)
    f_title, f_small, f_tick = _font(20 * scale, ja), _font(13 * scale, ja), _font(12 * scale, ja)
    pad_l, pad_r, pad_t, pad_b = 92 * scale, 28 * scale, 70 * scale, 46 * scale
    if compact:
        f_small, f_tick = _font(11 * scale, ja), _font(10 * scale, ja)
        pad_l, pad_r, pad_t, pad_b = 46 * scale, 12 * scale, 26 * scale, 22 * scale
    d.text((24 * scale, 16 * scale), title, font=f_title, fill=TEXT)
    if subtitle:
        d.text((24 * scale, 44 * scale), subtitle, font=f_small, fill=MUTED)

    forecast = {t(k): v for k, v in (forecast or {}).items() if v}
    pts = [(x, y) for s in series.values() for x, y in s]
    fpts = [(f[0], f[2]) for fc in forecast.values() for f in fc] + [(f[0], f[3]) for fc in forecast.values() for f in fc]
    if not pts:
        msg = t("가격 기록이 쌓이면 여기에 추이가 보여요")
        d.text(((W - d.textlength(msg, font=f_small)) / 2, H / 2 - 8 * scale), msg, font=f_small, fill=MUTED)
        return img
    xs = [p[0] for p in pts + fpts]
    ys = [p[1] for p in pts + fpts]
    x0, x1 = min(xs), max(xs)
    if x0 == x1:
        x0 -= dt.timedelta(days=1)
        x1 += dt.timedelta(days=1)
    y0, y1 = min(ys), max(ys)
    span = max(y1 - y0, y1 * 0.05, 1)
    y0, y1 = y0 - span * 0.12, y1 + span * 0.12
    pw, ph = W - pad_l - pad_r, H - pad_t - pad_b

    def X(v):
        return pad_l + (v - x0).days / max((x1 - x0).days, 1) * pw

    def Y(v):
        return pad_t + (1 - (v - y0) / (y1 - y0)) * ph

    n_grid = 3 if compact else 5
    for i in range(n_grid):  # horizontal grid + price labels
        v = y0 + (y1 - y0) * i / (n_grid - 1)
        yy = Y(v)
        d.line([(pad_l, yy), (W - pad_r, yy)], fill=GRID, width=scale)
        lab = f"{v / 10000:,.1f}만" if not ja else f"{v / 1000:,.0f}k"
        d.text((pad_l - 8 * scale - d.textlength(lab, font=f_tick), yy - 7 * scale), lab, font=f_tick, fill=MUTED)
    days = (x1 - x0).days
    step = max(1, days // (4 if compact else 6))
    k = 0
    while k <= days:  # date labels
        v = x0 + dt.timedelta(days=k)
        lab = v.strftime("%m/%d")
        d.text((X(v) - d.textlength(lab, font=f_tick) / 2, H - pad_b + (6 if compact else 12) * scale), lab,
               font=f_tick, fill=MUTED)
        k += step

    names = list(series.keys())
    if forecast:                                 # bands first, under the price lines
        over = Image.new("RGBA", img.size, (0, 0, 0, 0))
        od = ImageDraw.Draw(over)
        for name, fc in forecast.items():
            c = COLORS[(names.index(name) if name in names else 0) % len(COLORS)]
            poly = [(X(f[0]), Y(f[3])) for f in fc] + [(X(f[0]), Y(f[2])) for f in reversed(fc)]
            if len(poly) >= 3:
                od.polygon(poly, fill=(*c[:3], 46))
        img.paste(Image.alpha_composite(img.convert("RGBA"), over).convert("RGB"))
        d = ImageDraw.Draw(img)
        for name, fc in forecast.items():
            c = COLORS[(names.index(name) if name in names else 0) % len(COLORS)]
            line = [(X(f[0]), Y(f[1])) for f in fc]
            for j in range(len(line) - 1):           # dashed: every other segment
                if j % 2 == 0:
                    d.line([line[j], line[j + 1]], fill=c, width=max(1, (1 if compact else 2) * scale))
            if line:
                lab = t("예상")
                d.text((min(line[-1][0] + 4 * scale, W - pad_r - d.textlength(lab, font=f_tick)),
                        line[-1][1] - 16 * scale), lab, font=f_tick, fill=MUTED)

    for i, (name, s) in enumerate(series.items()):
        c = COLORS[i % len(COLORS)]
        if len(s) > 1:
            d.line([(X(x), Y(y)) for x, y in s], fill=c, width=(2 if compact else 3) * scale, joint="curve")
        for x, y in s:
            r = (3 if compact else 4) * scale
            d.ellipse([X(x) - r, Y(y) - r, X(x) + r, Y(y) + r], fill=c)
        lo = min(s, key=lambda p: p[1])  # mark the series low
        lab = t("최저 ") + f"{lo[1]:,.0f}"
        lw = d.textlength(lab, font=f_tick)
        tx = X(lo[0]) + 6 * scale
        if tx + lw > W - 4 * scale:
            tx = X(lo[0]) - lw - 6 * scale
        d.text((tx, Y(lo[1]) + 6 * scale), lab, font=f_tick, fill=c)
    # legend, right-aligned on the title row
    x = W - pad_r
    for i, name in reversed(list(enumerate(series.keys()))):
        c = COLORS[i % len(COLORS)]
        tw = d.textlength(name, font=f_small)
        x -= tw
        ty = (5 if compact else 20) * scale
        d.text((x, ty), name, font=f_small, fill=TEXT)
        x -= 14 * scale
        d.ellipse([x, ty + 4 * scale, x + 9 * scale, ty + 13 * scale], fill=c)
        x -= 16 * scale
    return img


def to_png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def watch_series(db, w: dict, days: int = 30) -> dict[str, list]:
    """Daily lowest 'best' price per date pair (fixed) or the whole window (flex)."""
    out = {}
    suffix = "|bag" if w.get("include_bag") else ""
    if w["mode"] == "flex":
        for src, label in (("best", "왕복"), ("combo", "편도 2장")):
            rows = db.history(w["id"], "flex" + suffix, src, days=days)
            if rows:
                out[label] = daily_min(rows)
        if "편도 2장" not in out:   # no conditioned one-way data yet (Naver off): calendar sums instead
            rows = db.history(w["id"], "flex" + suffix, "calendar", days=days)
            if rows:
                out["편도 캘린더"] = daily_min(rows)
        return out
    keys = []
    for p in w.get("date_pairs", []):
        dep, ret = p[0], (p[1] if len(p) > 1 else "")
        label = f"{dep[5:].replace('-', '/')}~{ret[5:].replace('-', '/')}" if ret else dep[5:].replace('-', '/')
        keys.append((f"{dep}|{ret}", label))
    for key, label in keys:
        rows = db.history(w["id"], key + suffix, "best", days=days)
        if rows:
            out[label] = daily_min(rows)
    return out


def watch_forecast(w: dict, series: dict, curve: dict, is_peak, days: int = 14) -> dict:
    """Fixed-date watches: a 2-week outlook per date pair, from how fares usually rise before departure."""
    from . import detector
    if w["mode"] == "flex":
        return {}
    out = {}
    for p in w.get("date_pairs", []):
        dep, ret = p[0], (p[1] if len(p) > 1 else "")
        label = f"{dep[5:].replace('-', '/')}~{ret[5:].replace('-', '/')}" if ret else dep[5:].replace('-', '/')
        s = series.get(label)
        if not s or len(s) < 2 or s[-1][0] < dt.date.today() - dt.timedelta(days=2):
            continue
        try:
            fc = detector.forecast(s, dep, curve, is_peak(dep, ret), days)
        except Exception:  # noqa: BLE001
            fc = []
        if fc:
            out[label] = fc
    return out


def subtitle(w: dict) -> str:
    if w["mode"] == "flex":
        return "최근 30일 하루 최저가 · 왕복 / 편도 2장 (시간대·수하물 조건 적용)"
    return "최근 30일 하루 최저가" + (" · 위탁수하물 포함" if w.get("include_bag") else "")
