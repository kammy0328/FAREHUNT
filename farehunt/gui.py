"""FAREHUNT desktop UI (CustomTkinter, dark)."""
from __future__ import annotations

import datetime as dt
import json
import os
import queue
import sys
import threading
import time
import webbrowser

import tkinter as tk

import customtkinter as ctk
from PIL import Image, ImageTk

from . import notify
from .config import APP_NAME, DB_PATH, backup_before_upgrade, SERPAPI_FREE, VERSION, Settings, estimate_monthly, new_watch
from .db import DB
from .engine import Engine, fmt
from .links import all_links
from . import airlines, anim, fonts, fx, holidays_kr_jp, i18n, links, places, popup, updater

fonts.load()
from .pickers import DateRangePicker, PlacePicker
from .scheduler import SALES_ID, Scheduler
from .sources import google as google_src

# Palette: quiet neutrals, one accent used sparingly, status colors as tinted text
BG = "#0b0c0f"
PANEL = "#15171c"       # page panels / inputs
CARD = "#15171c"        # card surface
CARD_HI = "#1d2027"     # hover / elevated
LINE = "#262a32"        # hairlines, borders
TEXT = "#eceef2"
MUTED = "#9aa1ad"       # secondary text
FAINT = "#6b7280"       # tertiary text
ACCENT = "#ff6a3d"
ACCENT_HI = "#ff8257"
GOOD = "#34d399"
GOOD_BG = "#10291f"
WARN = "#fbbf24"
WARN_BG = "#2b230e"
BAD = "#f87171"
BAD_BG = "#2d1517"
TIER_COLOR = {"mega": (ACCENT, "#33180f"), "deal": (GOOD, GOOD_BG), "sale": ("#7aa2f7", "#16203a"),
              "fault": (BAD, BAD_BG)}
TIER_NAME = {"mega": "역대급", "deal": "특가", "sale": "공지", "fault": "문제", "jpsite": "일본가"}


def resource(rel: str) -> str:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(base, rel)


import weakref

_CTK_FONTS: list = []   # weak refs, so a language switch can swap the family in place (CTkFont is unhashable)
UI_FAMILIES = {"Malgun Gothic", "Yu Gothic UI", "Noto Sans CJK KR", "Noto Sans CJK JP"}


def font(size=13, weight="normal"):
    fam, wt = fonts.family(weight == "bold", FAM)
    f = ctk.CTkFont(family=fam, size=size, weight=wt)
    _CTK_FONTS.append(weakref.ref(f))
    if len(_CTK_FONTS) > 4000:
        _CTK_FONTS[:] = [r for r in _CTK_FONTS if r() is not None]
    return f


def ago(ts):
    if not ts:
        return "아직 없음"
    s = time.time() - ts
    if s < 60:
        return "방금"
    if s < 3600:
        return f"{int(s // 60)}분 전"
    if s < 86400:
        return f"{int(s // 3600)}시간 전"
    return f"{int(s // 86400)}일 전"


def set_autostart(enable: bool):
    if sys.platform != "win32":
        return
    import winreg
    key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0,
                         winreg.KEY_SET_VALUE)
    try:
        if enable:
            exe = sys.executable if getattr(sys, "frozen", False) else f'{sys.executable} "{os.path.abspath(sys.argv[0])}"'
            cmd = f'"{exe}" --minimized' if getattr(sys, "frozen", False) else f"{exe} --minimized"
            winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, cmd)
        else:
            try:
                winreg.DeleteValue(key, APP_NAME)
            except FileNotFoundError:
                pass
    finally:
        winreg.CloseKey(key)


def autostart_enabled() -> bool:
    if sys.platform != "win32":
        return False
    import winreg
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run")
        winreg.QueryValueEx(key, APP_NAME)
        return True
    except OSError:
        return False


WEEKDAYS = "월화수목금토일"


SOURCE_LABEL = {"google": "구글", "skyscanner": "스카이스캐너", "naver": "네이버"}


def city_name(code):
    p = places.BY_CODE.get((code or "").upper())
    return p.name.split()[0] if p else code


def date_txt(dep, ret=""):
    def one(x):
        try:
            d = dt.date.fromisoformat(x)
            return f"{d.month}/{d.day}({WEEKDAYS[d.weekday()]})"
        except (TypeError, ValueError):
            return x or ""
    return f"{one(dep)} ~ {one(ret)}" if ret else one(dep)


def note_txt(source_name, extra, ts, tail=""):
    parts = []
    if source_name:
        parts.append(f"{source_name} 최저")
    extra = extra or {}
    if "bag" in extra:
        if not extra["bag"]:
            parts.append("수하물 포함 운임")
        else:
            est = " 추정" if not extra.get("bag_known", True) else ""
            parts.append(f"운임 {extra['base']:,.0f}원 + 수하물{est} {extra['bag']:,.0f}원")
    if tail:
        parts.append(tail)
    parts.append(ago(ts))
    return "  ·  ".join(parts)


def leg_text(leg: dict) -> str:
    dep, arr = leg.get("dep", ""), leg.get("arr", "")
    plus = ""
    if arr[:10] and dep[:10] and arr[:10] != dep[:10]:
        try:
            plus = f"(+{(dt.date.fromisoformat(arr[:10]) - dt.date.fromisoformat(dep[:10])).days})"
        except ValueError:
            pass
    stops = "직항" if not leg.get("stops") else f"{leg['stops']}회 경유"
    m = leg.get("dur_min")
    dur = f" {int(m) // 60}시간 {int(m) % 60:02d}분" if m else ""
    air = (leg.get("airline") or "") + (f" {leg['flight']}" if leg.get("flight") else "")
    return f"{date_txt(dep[:10])} {dep[11:16]} {leg.get('from', '')} → {arr[11:16]}{plus} {leg.get('to', '')}  ·  {stops}{dur}  ·  {air}"


# ====================================================================== widgets
class Btn(ctk.CTkButton):
    def __init__(self, master, text, command=None, kind="ghost", width=90, **kw):
        styles = {
            "primary": dict(fg_color=ACCENT, hover_color=ACCENT_HI, text_color="#fff", border_width=0),
            "ghost": dict(fg_color="transparent", hover_color=CARD_HI, text_color=TEXT, border_width=1,
                          border_color=LINE),
            "danger": dict(fg_color="transparent", hover_color=BAD_BG, text_color=BAD, border_width=0),
        }
        super().__init__(master, text=text, command=command, width=width, height=34, corner_radius=8,
                         font=font(12, "bold"), **styles[kind], **kw)


class SmallBtn(ctk.CTkButton):
    def __init__(self, master, text, command=None, kind="ghost"):
        styles = {
            "primary": dict(fg_color=ACCENT, hover_color=ACCENT_HI, text_color="#fff", border_width=0),
            "ghost": dict(fg_color="transparent", hover_color=CARD_HI, text_color=TEXT, border_width=1,
                          border_color=LINE),
            "danger": dict(fg_color="transparent", hover_color=BAD_BG, text_color=BAD, border_width=0),
        }
        super().__init__(master, text=text, command=command, height=28, corner_radius=7,
                         width=max(44, 12 * len(text) + 14), font=font(11, "bold"), **styles[kind])


class RoundCard(tk.Frame):
    """A rounded, hairline-bordered card whose inside is a plain (fast) tk.Frame.
    pack() places the rounded shell; children go into the card itself."""

    def __init__(self, parent, radius=12, bg=None):
        bg = bg or CARD
        self.outer = ctk.CTkFrame(parent, fg_color=bg, corner_radius=radius, border_width=1, border_color=LINE)
        super().__init__(self.outer, bg=bg)
        tk.Frame.pack(self, fill="both", expand=True, padx=6, pady=5)

    def pack(self, **kw):
        self.outer.pack(**kw)


class Segment(tk.Canvas):
    """Segmented control with a highlight that slides to the chosen option."""

    def __init__(self, parent, values, value=None, command=None, variable=None, bg=None, size=9):
        self.values, self.command, self.variable = list(values), command, variable
        self.value = (variable.get() if variable is not None else value) or self.values[0]
        self._bg = bg or BG
        self._f = cfont(size, True)
        self._padx, self._h = px(16), self._f.metrics("linespace") + px(14)
        self._ws = [self._f.measure(i18n.tr(v)) + 2 * self._padx for v in self.values]
        super().__init__(parent, width=sum(self._ws) + px(6), height=self._h + px(6), bg=self._bg,
                         highlightthickness=0, bd=0, cursor="hand2")
        self._x = self._target_x()
        self._job = None
        self._draw()
        self.bind("<Button-1>", self._click)

    def _target_x(self):
        return px(3) + sum(self._ws[:self.values.index(self.value)])

    def _rr(self, x1, y1, x2, y2, r, **kw):
        pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2,
               x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
        return self.create_polygon(pts, smooth=True, **kw)

    def _draw(self):
        self.delete("all")
        W, H = int(self["width"]), int(self["height"])
        self._rr(0, 0, W - 1, H - 1, px(9), fill=PANEL, outline=LINE)
        i = self.values.index(self.value)
        self._thumb = self._rr(self._x, px(3), self._x + self._ws[i], px(3) + self._h, px(7), fill=ACCENT, outline="")
        x = px(3)
        self._texts = []
        for v, w in zip(self.values, self._ws):
            self._texts.append(self.create_text(x + w / 2, px(3) + self._h / 2, text=v, font=self._f,
                                                fill="#ffffff" if v == self.value else MUTED))
            x += w

    def _click(self, e):
        x = px(3)
        for v, w in zip(self.values, self._ws):
            if x <= e.x < x + w:
                if v != self.value:
                    self.set(v, True)
                return
            x += w

    def get(self):
        return self.value

    def set(self, v, notify=False):
        if v not in self.values:
            return
        self.value = v
        if self.variable is not None:
            self.variable.set(v)
        start, end = self._x, self._target_x()
        steps = max(1, 170 // anim.FRAME_MS)
        if self._job:
            self.after_cancel(self._job)

        def step(i=1):
            self._x = start + (end - start) * anim.ease_out(i / steps)
            try:
                self._draw()
            except tk.TclError:
                return
            self._job = self.after(anim.FRAME_MS, step, i + 1) if i < steps else None
        step()
        if notify and self.command:
            self.after(180, lambda: self.command(v))


def label(master, text, size=13, color=TEXT, weight="normal", **kw):
    return ctk.CTkLabel(master, text=text, font=font(size, weight), text_color=color, **kw)


def entry(master, value="", width=200, placeholder="", show=None):
    e = ctk.CTkEntry(master, width=width, height=34, corner_radius=8, fg_color=PANEL, border_color=LINE,
                     text_color=TEXT, placeholder_text=placeholder, font=font(12), show=show)
    if value not in (None, ""):
        e.insert(0, str(value))
    return e


class _LazyPages(dict):
    """name -> page, built on first use."""

    def __init__(self, app, classes):
        super().__init__()
        self.app, self.classes, self.names, self.built = app, classes, list(classes), self

    def __missing__(self, name):
        self[name] = page = self.classes[name](self.app)
        return page


# ====================================================================== watch editor
class WatchEditor(ctk.CTkToplevel):
    HOURS = ["상관없음"] + [f"{h}시" for h in range(24)]
    PRESETS = [("상관없음", None), ("오전 6-12", [6, 12]), ("낮 9-16", [9, 16]),
               ("오후 12-18", [12, 18]), ("저녁 17-23", [17, 23])]
    INTERVALS = ["3", "6", "8", "12", "24", "48"]

    def __init__(self, app, watch: dict):
        super().__init__(app)
        self.app, self.w = app, dict(watch)
        self.title("감시 편집" if any(x["id"] == watch["id"] for x in app.s.watches()) else "감시 추가")
        self.attributes("-alpha", 0.0)
        self.geometry("680x860")
        self.minsize(640, 600)
        self.configure(fg_color=BG)
        self.transient(app)
        self.after(50, self.grab_set)
        w = self.w
        self.auto_name = w["name"] in ("새 감시", "") or w["name"] == self._auto_name(w["origin"], w["destination"], w["mode"])

        body = SmoothScrollFrame(self, fg_color=BG)
        body.pack(fill="both", expand=True, padx=14, pady=(14, 0))
        self.body = body

        def section(title, hint=None):
            c = ctk.CTkFrame(body, fg_color=CARD, corner_radius=12)
            c.pack(fill="x", padx=4, pady=6)
            label(c, title, 14, weight="bold").pack(anchor="w", padx=16, pady=(12, 0))
            if hint:
                label(c, hint, 11, MUTED, wraplength=580, justify="left").pack(anchor="w", padx=16)
            inner = ctk.CTkFrame(c, fg_color="transparent")
            inner.pack(fill="x", padx=16, pady=(8, 14))
            return inner

        # ---------------- route
        s = section("어디로?", "도시 이름, 초성(ㅇㅅㅋ), 영어, 공항 코드, 국가 이름으로 찾을 수 있어요")
        route = ctk.CTkFrame(s, fg_color="transparent")
        route.pack(fill="x")
        self.p_from = PlacePicker(route, self, "출발", w["origin"], self._route_changed, width=230,
                                  exclude=lambda: self.p_to.get())
        self.p_from.pack(side="left", anchor="n")
        ctk.CTkButton(route, text="⇄", width=40, height=40, corner_radius=9, fg_color=CARD_HI, hover_color=LINE,
                      font=font(16, "bold"), command=self._swap).pack(side="left", padx=10, pady=(19, 0), anchor="n")
        self.p_to = PlacePicker(route, self, "도착", w["destination"], self._route_changed, width=230,
                                exclude=lambda: self.p_from.get())
        self.p_to.pack(side="left", anchor="n")
        row = ctk.CTkFrame(s, fg_color="transparent")
        row.pack(fill="x", pady=(8, 0))
        label(row, "국가로 찾기", 12, MUTED).pack(side="left")
        self.country = ctk.CTkOptionMenu(row, values=places.countries(), width=150, height=30,
                                         fg_color=CARD_HI, button_color=LINE, button_hover_color=ACCENT,
                                         dropdown_fg_color=CARD_HI, font=font(12), dropdown_font=font(12),
                                         command=lambda c: self.p_to.show_country(c))
        self.country.set("도착 국가 선택")
        self.country.pack(side="left", padx=8)
        pop = ctk.CTkFrame(s, fg_color="transparent")
        pop.pack(fill="x", pady=(8, 0))
        label(pop, "인기", 12, MUTED).pack(side="left", padx=(0, 6))
        for p in places.POPULAR:
            if p.country == "한국":
                continue
            SmallBtn(pop, p.name, lambda c=p.code: self.p_to.set(c)).pack(side="left", padx=2)

        # ---------------- when
        s = section("언제?")
        self.mode = ctk.StringVar(value="상시 감시" if w["mode"] == "flex" else "날짜 지정")
        Segment(s, ["날짜 지정", "상시 감시"], variable=self.mode, command=lambda _: self._toggle_mode(),
                bg=CARD).pack(anchor="w")
        self.when = ctk.CTkFrame(s, fg_color="transparent")
        self.when.pack(fill="x", pady=(10, 0))

        self.fixed_box = ctk.CTkFrame(self.when, fg_color="transparent")
        self.pairs = [list(p) + ([""] if len(p) == 1 else []) for p in w.get("date_pairs", [])]
        self.pairs_frame = ctk.CTkFrame(self.fixed_box, fg_color="transparent")
        self.pairs_frame.pack(fill="x")
        Btn(self.fixed_box, "+ 날짜 추가 (달력)", self._add_dates, "primary", width=150).pack(anchor="w", pady=(6, 0))

        self.flex_box = ctk.CTkFrame(self.when, fg_color="transparent")
        r = ctk.CTkFrame(self.flex_box, fg_color="transparent")
        r.pack(fill="x")
        self.l_days = label(r, "", 13, TEXT, "bold")
        self.l_days.pack(anchor="w")
        self.s_days = ctk.CTkSlider(r, from_=14, to=180, number_of_steps=166, width=420, progress_color=ACCENT,
                                    button_color=ACCENT, button_hover_color=ACCENT_HI,
                                    command=lambda v: self._days_changed())
        self.s_days.set(int(w["flex_days_ahead"]))
        self.s_days.pack(anchor="w", pady=(4, 8))
        r2 = ctk.CTkFrame(self.flex_box, fg_color="transparent")
        r2.pack(fill="x")
        label(r2, "여행 기간", 12).pack(side="left")
        nights = [f"{n}박 {n + 1}일" for n in range(1, 15)]
        self.o_tmin = self._menu(r2, nights, f"{int(w['flex_trip_min'])}박 {int(w['flex_trip_min']) + 1}일", 110)
        self.o_tmin.pack(side="left", padx=8)
        label(r2, "~", 12).pack(side="left")
        self.o_tmax = self._menu(r2, nights, f"{int(w['flex_trip_max'])}박 {int(w['flex_trip_max']) + 1}일", 110)
        self.o_tmax.pack(side="left", padx=8)

        # ---------------- conditions
        s = section("조건")
        self.time_rows = {}
        for key, title in (("outbound_hours", "가는 편 출발"), ("return_hours", "오는 편 출발")):
            f = ctk.CTkFrame(s, fg_color="transparent")
            f.pack(fill="x", pady=3)
            label(f, title, 12, width=90, anchor="w").pack(side="left")
            rng = w.get(key)
            a = self._menu(f, self.HOURS, f"{rng[0]}시" if rng else "상관없음", 92)
            a.pack(side="left")
            label(f, "~", 12).pack(side="left", padx=4)
            b = self._menu(f, self.HOURS, f"{rng[1]}시" if rng else "상관없음", 92)
            b.pack(side="left")
            pf = ctk.CTkFrame(s, fg_color="transparent")
            pf.pack(fill="x", padx=(90, 0), pady=(0, 6))
            presets = self.PRESETS + ([("저녁~새벽 17-01", [17, 1])] if key == "return_hours" else [])
            for i, (name, val) in enumerate(presets):
                SmallBtn(pf, name, lambda a=a, b=b, v=val: (a.set(f"{v[0]}시" if v else "상관없음"),
                                                          b.set(f"{v[1]}시" if v else "상관없음"),
                                                          self._update_cost())).grid(row=i // 3, column=i % 3, padx=2, pady=2, sticky="ew")
            for col in range(3):
                pf.grid_columnconfigure(col, weight=1, uniform="preset")
            self.time_rows[key] = (a, b)
        self.l_wrap = label(s, "", 11, MUTED, wraplength=500, justify="left", anchor="w")
        self.l_wrap.pack(anchor="w", padx=(90, 0))
        f = ctk.CTkFrame(s, fg_color="transparent")
        f.pack(fill="x", pady=(6, 0))
        label(f, "인원", 12, width=90, anchor="w").pack(side="left")
        self.o_adults = self._menu(f, [f"성인 {n}명" for n in range(1, 10)], f"성인 {w['adults']}명", 110)
        self.o_adults.pack(side="left")
        self.v_nonstop = ctk.BooleanVar(value=w["nonstop_only"])
        ctk.CTkCheckBox(f, text="직항만", variable=self.v_nonstop, font=font(12), fg_color=ACCENT,
                        hover_color=ACCENT_HI).pack(side="left", padx=16)
        self.v_bag = ctk.BooleanVar(value=w.get("include_bag", True))
        ctk.CTkCheckBox(s, text="위탁수하물 1개 포함 가격으로 비교 (요금표는 설정에서 수정)", variable=self.v_bag,
                        font=font(12), fg_color=ACCENT, hover_color=ACCENT_HI).pack(anchor="w", pady=(10, 0))

        # ---------------- alerts
        s = section("알림 기준", "평소 가격(최근 30일 중앙값)보다 얼마나 싸면 알릴지 정해요")
        self.l_deal = label(s, "", 12)
        self.l_deal.pack(anchor="w")
        self.s_deal = ctk.CTkSlider(s, from_=5, to=50, number_of_steps=45, width=420, progress_color=GOOD,
                                    button_color=GOOD, button_hover_color=GOOD, command=lambda v: self._pct_changed())
        self.s_deal.set(float(w["deal_pct"]))
        self.s_deal.pack(anchor="w", pady=(2, 8))
        self.l_mega = label(s, "", 12)
        self.l_mega.pack(anchor="w")
        self.s_mega = ctk.CTkSlider(s, from_=10, to=70, number_of_steps=60, width=420, progress_color=ACCENT,
                                    button_color=ACCENT, button_hover_color=ACCENT_HI, command=lambda v: self._pct_changed())
        self.s_mega.set(float(w["mega_pct"]))
        self.s_mega.pack(anchor="w", pady=(2, 8))
        f = ctk.CTkFrame(s, fg_color="transparent")
        f.pack(fill="x")
        label(f, "목표가", 12, width=90, anchor="w").pack(side="left")
        self.e_target = entry(f, f"{int(w.get('target_price') or 0):,}" if w.get("target_price") else "", 140, "없음")
        self.e_target.pack(side="left")
        label(f, "원 이하면 무조건 역대급 알림", 12, MUTED).pack(side="left", padx=8)
        sug = self._target_suggestion(w)
        if sug:
            tf = tk.Frame(s, bg=PANEL)
            tf.pack(anchor="w", pady=px((4, 0)))
            T(tf, f"추천 {sug['price']:,}원  (기록 {sug['days']}일 중 하위 20%, 최저 {sug['low']:,.0f}원)", 9, MUTED, bg=PANEL).pack(side="left")
            Link(tf, "  적용", lambda v=sug["price"]: (self.e_target.delete(0, "end"), self.e_target.insert(0, f"{v:,}")),
                 ACCENT, ACCENT_HI, 9, True, bg=PANEL).pack(side="left")
        self.v_open = ctk.BooleanVar(value=w.get("auto_open_on_mega", True))
        ctk.CTkCheckBox(s, text="역대급 특가면 예약 페이지 자동으로 열기", variable=self.v_open, font=font(12),
                        fg_color=ACCENT, hover_color=ACCENT_HI).pack(anchor="w", pady=(10, 0))

        # ---------------- sources
        s = section("조회 사이트 · 주기")
        src = w.get("sources", {})
        self.v_src = {}
        for k, t in [("skyscanner", "스카이스캐너 (트립닷컴·익스피디아 등 판매처 포함)"),
                     ("google", "구글 항공편"), ("naver", "네이버 항공권 (국내 여행사 포함, 조회에 1분 정도)")]:
            v = ctk.BooleanVar(value=bool(src.get(k)))
            v.trace_add("write", lambda *_: self._update_cost())
            self.v_src[k] = v
            ctk.CTkCheckBox(s, text=t, variable=v, font=font(12), fg_color=ACCENT,
                            hover_color=ACCENT_HI).pack(anchor="w", pady=2)
        f = ctk.CTkFrame(s, fg_color="transparent")
        f.pack(fill="x", pady=(8, 0))
        iv = f"{float(w['interval_hours']):g}"
        self.o_int = self._menu(f, [f"{x}시간마다" for x in self.INTERVALS] + ([] if iv in self.INTERVALS else [f"{iv}시간마다"]),
                                f"{iv}시간마다", 130)
        self.o_int.pack(side="left")
        self.v_adapt = ctk.BooleanVar(value=w.get("adaptive", True))
        ctk.CTkCheckBox(f, text="자동 주기 조절", variable=self.v_adapt, font=font(12), fg_color=ACCENT,
                        hover_color=ACCENT_HI).pack(side="left", padx=(14, 0))
        label(s, "출발이 가깝거나 가격이 자주 바뀌면 더 자주, 조용하면 덜 확인해요", 11, FAINT).pack(anchor="w", pady=(4, 0))
        self.v_near = ctk.BooleanVar(value=int(w.get("nearby_days", 2)) > 0)
        self.cb_near = ctk.CTkCheckBox(s, text="주변 날짜도 확인 (±2일)", variable=self.v_near, font=font(12),
                                       fg_color=ACCENT, hover_color=ACCENT_HI)
        self.cb_near.pack(anchor="w", pady=(8, 0))
        self.v_alt = ctk.BooleanVar(value=w.get("alt_airports", True))
        ctk.CTkCheckBox(s, text="대체 공항도 비교 (예: 청주, 고베 · 네이버로 하루 한 번, 이동비 포함)", variable=self.v_alt,
                        font=font(12), fg_color=ACCENT, hover_color=ACCENT_HI).pack(anchor="w", pady=(8, 0))
        tf_ = ctk.CTkFrame(s, fg_color="transparent")
        tf_.pack(fill="x", pady=(8, 0))
        label(tf_, "알림 횟수 목표", 12).pack(side="left")
        self.o_target = ctk.CTkOptionMenu(tf_, values=["끔", "월 2회", "월 4회", "월 8회"], width=100, font=font(12),
                                          fg_color=CARD_HI, button_color=CARD_HI, button_hover_color=LINE)
        tg_ = int(w.get("alerts_target", 4) or 0)
        self.o_target.set(f"월 {tg_}회" if tg_ else "끔")
        self.o_target.pack(side="left", padx=(10, 8))
        label(tf_, "알림이 너무 많거나 적으면 특가 기준 %를 하루 한 번 자동으로 조정해요", 11, FAINT).pack(side="left")
        pf = ctk.CTkFrame(s, fg_color="transparent")
        pf.pack(fill="x", pady=(8, 0))
        label(pf, "동행 인원 확인", 12).pack(side="left")
        self.o_party = ctk.CTkOptionMenu(pf, values=["끔", "2명", "3명", "4명"], width=90, font=font(12),
                                         fg_color=CARD_HI, button_color=CARD_HI, button_hover_color=LINE)
        ps = int(w.get("party_size", 2) or 0)
        self.o_party.set(f"{ps}명" if ps >= 2 else "끔")
        self.o_party.pack(side="left", padx=(10, 8))
        label(pf, "좋은 가격이면 이 인원으로도 같은 가격인지 네이버로 한 번 더 확인", 11, FAINT).pack(side="left")
        self.l_cost = label(s, "", 11, MUTED, justify="left", wraplength=580)
        self.l_cost.pack(anchor="w", pady=(8, 0))

        # ---------------- name
        s = section("이름 · 메모")
        self.e_name = entry(s, w["name"], 560, "자동으로 지어져요")
        self.e_name.pack(anchor="w")
        self.e_name.bind("<Key>", lambda _e: setattr(self, "auto_name", False))
        self.e_note = entry(s, w.get("note", ""), 560, "메모 (선택)")
        self.e_note.pack(anchor="w", pady=(6, 0))

        bar = ctk.CTkFrame(self, fg_color=BG)
        bar.pack(fill="x", padx=18, pady=12)
        self.l_err = label(bar, "", 12, BAD)
        self.l_err.pack(side="left")
        Btn(bar, "저장", self._save, "primary").pack(side="right")
        Btn(bar, "취소", lambda: popup.close_popup(self)).pack(side="right", padx=8)

        self._render_pairs()
        self._days_changed()
        self._pct_changed()
        self._toggle_mode()
        self.bind("<Button-1>", self._click_outside, add="+")
        popup.open_popup(self, app)

    # ------------------------------------------------------------------ helpers
    def _menu(self, parent, values, current, width):
        m = ctk.CTkOptionMenu(parent, values=values, width=width, height=32, fg_color=CARD_HI, button_color=LINE,
                              button_hover_color=ACCENT, dropdown_fg_color=CARD_HI, font=font(12),
                              dropdown_font=font(12), command=lambda _v: self._update_cost())
        m.set(current)
        return m

    def _click_outside(self, e):
        for p in (self.p_from, self.p_to):
            if p.popup and not str(e.widget).startswith(str(p.popup)) and not str(e.widget).startswith(str(p.entry)):
                p._commit_typed()
                p.close()

    @staticmethod
    def _auto_name(o, d, mode):
        return f"{places.describe(o).split(' (')[0]}→{places.describe(d).split(' (')[0]} {'상시' if mode == 'flex' else '일정'}"

    def _route_changed(self):
        if getattr(self, "auto_name", False) and hasattr(self, "e_name"):
            self.e_name.delete(0, "end")
            self.e_name.insert(0, self._auto_name(self.p_from.get(), self.p_to.get(),
                                                   "flex" if self.mode.get() == "상시 감시" else "fixed"))

    def _swap(self):
        a, b = self.p_from.get(), self.p_to.get()
        self.p_from.set(b)
        self.p_to.set(a)

    def _toggle_mode(self):
        flex = self.mode.get() == "상시 감시"
        self.fixed_box.pack_forget()
        self.flex_box.pack_forget()
        (self.flex_box if flex else self.fixed_box).pack(fill="x")
        self._route_changed()
        self._update_cost()

    def _days_changed(self):
        d = int(self.s_days.get())
        self.l_days.configure(text=f"오늘부터 {d}일 안에 출발하는 모든 날짜를 매번 훑어요 (~{(dt.date.today() + dt.timedelta(days=d)):%m/%d})")
        self._update_cost()

    def _target_suggestion(self, w):
        from . import detector
        if not w.get("id"):
            return None
        try:
            rows = self.app.db.obs_with_depart(w["id"], days=60)
        except Exception:  # noqa: BLE001
            return None
        return detector.suggest_target(rows)

    def _pct_changed(self):
        self.l_deal.configure(text=f"특가: 평소보다 {int(self.s_deal.get())}% 이상 쌀 때")
        self.l_mega.configure(text=f"역대급: 평소보다 {int(self.s_mega.get())}% 이상 싸고 최저가 갱신일 때")

    def _render_pairs(self):
        for c in self.pairs_frame.winfo_children():
            c.destroy()
        if not self.pairs:
            label(self.pairs_frame, "아직 날짜가 없어요. 달력에서 골라주세요.", 12, MUTED).pack(anchor="w")
        for i, (dep, ret) in enumerate(self.pairs):
            chip = ctk.CTkFrame(self.pairs_frame, fg_color=PANEL, corner_radius=9)
            chip.pack(fill="x", pady=3)
            try:
                d0 = dt.date.fromisoformat(dep)
                txt = date_txt(dep, ret)
                if ret:
                    n = (dt.date.fromisoformat(ret) - d0).days
                    txt += f"   ·   {n}박 {n + 1}일"
                else:
                    txt += "   ·   편도"
                if d0 <= dt.date.today():
                    txt += "   ·   지난 날짜"
            except ValueError:
                txt = f"{dep} ~ {ret}"
            label(chip, txt, 13, TEXT, "bold").pack(side="left", padx=12, pady=8)
            SmallBtn(chip, "삭제", lambda i=i: self._del_pair(i), "danger").pack(side="right", padx=8)
            SmallBtn(chip, "변경", lambda i=i: self._edit_pair(i)).pack(side="right")
        self._update_cost()

    def _add_dates(self):
        def done(dep, ret):
            if [dep, ret] not in self.pairs:
                self.pairs.append([dep, ret])
                self.pairs.sort()
            self._render_pairs()
        last = self.pairs[-1] if self.pairs else None
        DateRangePicker(self, done, dt.date.fromisoformat(last[0]) if last else None)

    def _edit_pair(self, i):
        dep, ret = self.pairs[i]

        def done(d, r):
            self.pairs[i] = [d, r]
            self.pairs.sort()
            self._render_pairs()
        try:
            DateRangePicker(self, done, dt.date.fromisoformat(dep), dt.date.fromisoformat(ret) if ret else None)
        except ValueError:
            DateRangePicker(self, done)

    def _del_pair(self, i):
        self.pairs.pop(i)
        self._render_pairs()

    @staticmethod
    def _hour(v):
        return None if v == "상관없음" else int(v.rstrip("시"))

    def _collect(self):
        w = dict(self.w)
        w["origin"] = self.p_from.get()
        w["destination"] = self.p_to.get()
        w["mode"] = "flex" if self.mode.get() == "상시 감시" else "fixed"
        w["date_pairs"] = [list(p) for p in self.pairs]
        w["flex_days_ahead"] = int(self.s_days.get())
        w["flex_trip_min"] = int(self.o_tmin.get().split("박")[0])
        w["flex_trip_max"] = int(self.o_tmax.get().split("박")[0])
        w["adults"] = int(self.o_adults.get().replace("성인", "").replace("명", "").strip())
        for key, (a, b) in self.time_rows.items():
            x, y = self._hour(a.get()), self._hour(b.get())
            w[key] = None if x is None and y is None else [0 if x is None else x, 23 if y is None else y]
        w["nonstop_only"] = self.v_nonstop.get()
        w["include_bag"] = self.v_bag.get()
        w["deal_pct"] = int(self.s_deal.get())
        w["mega_pct"] = int(self.s_mega.get())
        t = self.e_target.get().replace(",", "").replace("원", "").strip()
        w["target_price"] = int(t) if t.isdigit() else 0
        w["sources"] = {k: v.get() for k, v in self.v_src.items()}
        w["interval_hours"] = float(self.o_int.get().replace("시간마다", ""))
        w["auto_open_on_mega"] = self.v_open.get()
        if w.get("archived") and any(p and p[0] >= dt.date.today().isoformat() for p in w.get("date_pairs") or []):
            w["archived"], w["enabled"] = False, True        # new dates added: back to the active list
        w["adaptive"] = self.v_adapt.get()
        w["nearby_days"] = 2 if self.v_near.get() else 0
        w["alt_airports"] = self.v_alt.get()
        tv = self.o_target.get()
        w["alerts_target"] = 0 if tv == "끔" else int(tv.split()[1].rstrip("회"))
        pv = self.o_party.get()
        w["party_size"] = 0 if pv == "끔" else int(pv.rstrip("명"))
        w["name"] = self.e_name.get().strip() or self._auto_name(w["origin"], w["destination"], w["mode"])
        w["note"] = self.e_note.get().strip()
        return w

    def _update_cost(self):
        if hasattr(self, "l_wrap") and hasattr(self, "time_rows"):
            a, b = self.time_rows["return_hours"]
            x, y = self._hour(a.get()), self._hour(b.get())
            self.l_wrap.configure(text=(f"끝 시각이 시작보다 빠르면 다음날 새벽까지 포함해요: 귀국일 {x}시부터 다음날 {y}시 59분 출발까지 "
                                        "(다음날 새벽편은 네이버로 한 번 더 조회, 네이버를 끄면 스카이스캐너로)")
                                  if x is not None and y is not None and x > y else "")
        if not hasattr(self, "l_cost") or not hasattr(self, "o_int"):
            return
        try:
            w = self._collect()
        except Exception:
            return
        c = estimate_monthly(w, self.app.s.watches())
        txt = f"예상 월 사용량 · 구글 {c['google']}회 / 무료 {SERPAPI_FREE}회 · Apify 약 ${c['apify_usd']:.2f} (매달 무료 $5)"
        self.l_cost.configure(text=txt, text_color=WARN if c["google"] > SERPAPI_FREE or c["apify_usd"] > 5 else MUTED)

    def _save(self):
        try:
            w = self._collect()
        except ValueError as e:
            self.l_err.configure(text=f"입력값을 확인해 주세요 ({e})")
            return
        err = None
        if len(w["origin"]) != 3 or len(w["destination"]) != 3:
            err = "출발지와 도착지를 골라주세요"
        elif w["origin"] == w["destination"]:
            err = "출발지와 도착지가 같아요"
        elif w["mode"] == "fixed" and not w["date_pairs"]:
            err = "날짜를 하나 이상 추가해 주세요"
        elif w["flex_trip_min"] > w["flex_trip_max"]:
            err = "여행 기간 범위를 확인해 주세요"
        elif w["deal_pct"] >= w["mega_pct"]:
            err = "역대급 기준이 특가 기준보다 커야 해요"
        elif not any(w["sources"].values()):
            err = "조회 사이트를 하나 이상 켜 주세요"
        elif w["mode"] == "flex" and not w["sources"].get("skyscanner"):
            err = "상시 감시는 스카이스캐너가 켜져 있어야 해요"
        if err:
            self.l_err.configure(text=err)
            return
        old = next((x for x in self.app.s.watches() if x["id"] == w["id"]), None)
        if old and (old["origin"], old["destination"], old["flex_days_ahead"]) != (w["origin"], w["destination"], w["flex_days_ahead"]):
            self.app.db.clear_calendar(w["id"])
        self.app.s.upsert_watch(w)
        self.app.refresh_all()
        popup.close_popup(self)


class ConfirmDialog(ctk.CTkToplevel):
    """Small app-styled yes/no dialog."""

    def __init__(self, app, title, message, detail, ok_text, on_ok, danger=False):
        super().__init__(app, fg_color=BG)
        self.attributes("-alpha", 0.0)
        self.title(title)
        self.resizable(False, False)
        self.transient(app)
        box = tk.Frame(self, bg=BG)
        box.pack(padx=px(26), pady=px((22, 18)))
        T(box, message, 13, TEXT, True, bg=BG, wraplength=px(380)).pack(anchor="w")
        if detail:
            T(box, detail, 10, MUTED, bg=BG, wraplength=px(380)).pack(anchor="w", pady=px((6, 0)))
        bar = tk.Frame(box, bg=BG)
        bar.pack(fill="x", pady=px((20, 0)))

        def ok():
            popup.close_popup(self, then=on_ok)
        ctk.CTkButton(bar, text=ok_text, width=90, height=34, corner_radius=8, font=font(12, "bold"),
                      fg_color="#dc2626" if danger else ACCENT, hover_color="#b91c1c" if danger else ACCENT_HI,
                      command=ok).pack(side="right")
        ctk.CTkButton(bar, text="취소", width=80, height=34, corner_radius=8, font=font(12, "bold"),
                      fg_color=CARD_HI, hover_color=LINE, text_color=TEXT,
                      command=lambda: popup.close_popup(self)).pack(side="right", padx=8)
        self.bind("<Return>", lambda _e: ok())
        popup.open_popup(self, app)
        self.after(60, self.grab_set)


class ProgressWindow(ctk.CTkToplevel):
    """Live log of what the running check is doing (opened from '진행 상황' / the busy line)."""
    current = None

    @classmethod
    def show(cls, app):
        if cls.current is not None and cls.current.winfo_exists():
            cls.current.lift()
            return
        cls.current = cls(app)

    def __init__(self, app):
        super().__init__(app, fg_color=BG)
        self.attributes("-alpha", 0.0)
        self.app = app
        self.title("진행 상황")
        self.transient(app)
        self.geometry("620x460")
        head = tk.Frame(self, bg=BG)
        head.pack(fill="x", padx=px(20), pady=px((16, 6)))
        T(head, "진행 상황", 14, TEXT, True, bg=BG).pack(side="left")
        self.l_state = T(head, "", 10, MUTED, bg=BG)
        self.l_state.pack(side="right")
        self.live = T(self, "", 11, ACCENT, True, bg=BG)
        self.live.pack(anchor="w", padx=px(20))
        box = RoundCard(self)
        box.pack(fill="both", expand=True, padx=16, pady=(8, 16))
        self.txt = tk.Text(box, bg=CARD, fg=MUTED, font=F(9), relief="flat", bd=0, wrap="word",
                           padx=px(12), pady=px(10), highlightthickness=0, cursor="arrow")
        self.txt.pack(fill="both", expand=True)
        self.txt.tag_configure("now", foreground=TEXT, font=F(9, True))
        self.txt.tag_configure("time", foreground=FAINT)
        self.txt.tag_configure("head", foreground=ACCENT, font=F(9, True))
        self._n = 0
        self._spin = 0
        popup.open_popup(self, app)
        self._tick()

    def _tick(self):
        if not self.winfo_exists():
            return
        log = self.app.progress_log
        if len(log) != self._n:
            self.txt.configure(state="normal")
            self.txt.delete("1.0", "end")
            for i, e in enumerate(log):
                tag = "head" if e["text"].endswith("확인 시작") or e["text"] == "확인 끝" else (
                    "now" if i == len(log) - 1 else None)
                self.txt.insert("end", time.strftime("%H:%M:%S  ", time.localtime(e["ts"])), "time")
                self.txt.insert("end", e["text"] + "\n", tag)
            self.txt.configure(state="disabled")
            self.txt.see("end")
            self._n = len(log)
        sched = self.app.sched
        self._spin = (self._spin + 1) % 8
        if sched.busy:
            left = len(sched.pending)
            self.l_state.configure(text="⠋⠙⠹⠸⠼⠴⠦⠧"[self._spin] + f"  진행 중 · 대기 {left}개")
        else:
            self.l_state.configure(text="끝났어요")
        lv = self.app.pages["감시 목록"].live.get(sched.running_id) if sched.running_id else None
        self.live.configure(text=(f"지금까지 최저 {lv['price']:,.0f}원 ({SOURCE_LABEL.get(lv['source'], lv['source'])})"
                                  if lv else ""))
        self.after(120, self._tick)


class ChartWindow(ctk.CTkToplevel):
    def __init__(self, app, w):
        super().__init__(app)
        from PIL import Image
        from . import chart
        self.title(f"가격 추이 · {w['name']}")
        self.attributes("-alpha", 0.0)
        self.configure(fg_color=BG)
        self.transient(app)
        ser = chart.watch_series(app.db, w)
        img = chart.render(ser, w["name"], chart.subtitle(w) + " · 점선은 앞으로 2주 예상 범위", scale=max(2, round(UI["s"] * 2)),
                           tr=chart_tr(), forecast=chart.watch_forecast(w, ser, app.engine.rise_curve(), app.engine.is_peak))
        cimg = ctk.CTkImage(light_image=img, dark_image=img, size=(960, 440))
        ctk.CTkLabel(self, image=cimg, text="").pack(padx=12, pady=12)
        self._img = cimg
        rows = [r for r in app.db.latest(w["id"], 12) if r["source"] in ("google", "skyscanner", "naver")]
        if rows:
            names = {"google": "구글", "skyscanner": "스카이스캐너", "naver": "네이버"}
            txt = "최근 사이트별 최저가  " + "  ·  ".join(
                f"{names[r['source']]} {fmt(r['price'])}" for r in sorted({r['source']: r for r in reversed(rows)}.values(), key=lambda r: r['price']))
            label(self, txt, 12, MUTED).pack(anchor="w", padx=18, pady=(0, 14))
        popup.open_popup(self, app)


# ====================================================================== pages
# ---------------------------------------------------------------- light-weight widgets for the cards
# Plain tk widgets (not canvas-drawn CTk ones) keep resizing and refreshing fast.
FAM = "Malgun Gothic" if sys.platform == "win32" else "Noto Sans CJK KR"


def set_family():
    """Korean UI: Malgun Gothic. Japanese UI: Yu Gothic UI (Windows finds Hangul in fallback fonts)."""
    global FAM
    if i18n.lang() == "ja":
        FAM = "Yu Gothic UI" if sys.platform == "win32" else "Noto Sans CJK JP"
    else:
        FAM = "Malgun Gothic" if sys.platform == "win32" else "Noto Sans CJK KR"
    _FONTS.clear()


def chart_tr():
    return i18n.tr if i18n.lang() == "ja" else None
PITCH_COLOR = {"좁음": BAD, "평균": MUTED, "넓음": GOOD}
SRC_NAME = {"google": "구글", "skyscanner": "스카이스캐너", "naver": "네이버"}


# CustomTkinter scales its own widgets by the monitor DPI, but plain tk widgets don't follow it, so
# fonts, paddings and images in the cards are scaled by the same factor (UI["s"], set by App).
UI = {"s": 1.0}


def px(v):
    s = UI["s"]
    if isinstance(v, tuple):
        return tuple(round(x * s) for x in v)
    return round(v * s)


def F(size, bold=False):
    """Font in 'points' of the design (10 ≈ CTk's 13px) as a negative pixel size, DPI-scaled."""
    fam, wt = fonts.family(bold, FAM)
    return (fam, -max(1, round(size * 4 / 3 * UI["s"])), wt)


def T(parent, text, size=10, color=TEXT, bold=False, bg=CARD, **kw):
    return tk.Label(parent, text=text, font=F(size, bold), fg=color, bg=bg, anchor="w", justify="left", **kw)


def Tag(parent, text, fg, bg, size=9):
    """Quiet tinted tag (colored text on a dark tint)."""
    return tk.Label(parent, text=text, font=F(size, True), fg=fg, bg=bg, padx=px(7), pady=px(1))


def Link(parent, text, command, color=MUTED, hover=TEXT, size=9, bold=False, bg=CARD):
    b = tk.Label(parent, text=text, font=F(size, bold), fg=color, bg=bg, cursor="hand2")
    b.bind("<Button-1>", lambda _e: command())
    anim.hover(b, "fg", color, hover)
    return b


def Button(parent, text, command, primary=False, size=9, bg=CARD):
    if primary:
        b = tk.Label(parent, text=text, font=F(size, True), fg="#ffffff", bg=ACCENT, padx=px(14), pady=px(5),
                     cursor="hand2")
        anim.hover(b, "bg", ACCENT, ACCENT_HI)
    else:
        b = tk.Label(parent, text=text, font=F(size, True), fg=TEXT, bg=bg, padx=px(12), pady=px(4), cursor="hand2",
                     highlightthickness=1, highlightbackground=LINE, highlightcolor=LINE)
        anim.hover(b, "bg", bg, CARD_HI)
    b.bind("<Button-1>", lambda _e: command())
    return b


def row(parent, bg=CARD, **pack):
    f = tk.Frame(parent, bg=bg)
    f.pack(fill="x", **pack)
    return f


def hairline(parent, pady=px(10)):
    tk.Frame(parent, bg=LINE, height=max(1, px(1))).pack(fill="x", pady=px(pady))


def bag_tag(parent, extra, include_bag, bg=CARD):
    if not include_bag or "bag" not in (extra or {}):
        return Tag(parent, "수하물 별도", MUTED, CARD_HI)
    if not extra.get("bag"):
        return Tag(parent, "수하물 포함 운임", GOOD, GOOD_BG)
    est = " 추정" if not extra.get("bag_known", True) else ""
    return Tag(parent, f"수하물 +{extra['bag']:,.0f}원{est} 포함", WARN, WARN_BG)


def pitch_short(leg):
    p = airlines.pitch(leg)
    if not p:
        return None, None
    if p["source"] == "google":
        return f"좌석 {p['label']} {p['inches']:.0f}″", PITCH_COLOR[p["label"]]
    return f"좌석 {p['label']} {p['range'][0]}~{p['range'][1]}″ (항공사 기준)", PITCH_COLOR[p["label"]]


def seller_txt(source, agent):
    nm = SRC_NAME.get(source, source or "")
    agent = agent or ""
    return agent if nm and nm in agent else " · ".join(x for x in [nm, agent] if x)


# ---------------------------------------------------------------- card drawn on one canvas
# Every tk widget is a native window on Windows; scrolling dozens of them per card stutters.
# A card is therefore drawn as text/shapes on a single Canvas, with clickable tagged items.
import tkinter.font as tkfont

_FONTS: dict = {}


def cfont(size, bold=False):
    key = (size, bold, UI["s"])
    if key not in _FONTS:
        fam, wt = fonts.family(bold, FAM)
        _FONTS[key] = tkfont.Font(family=fam, size=-max(1, round(size * 4 / 3 * UI["s"])), weight=wt)
    return _FONTS[key]


def canvas_tween(cv, item, opt, start, to, ms=130):
    steps = max(1, ms // anim.FRAME_MS)

    def step(i=1):
        try:
            cv.itemconfigure(item, **{opt: anim.mix(start, to, anim.ease_out(i / steps))})
        except tk.TclError:
            return
        if i < steps:
            cv.after(anim.FRAME_MS, step, i + 1)
    step()


_CHART_CACHE: dict = {}


class CardCanvas:
    def __init__(self, page, parent, w, width):
        self.page, self.app, self.w = page, page.app, w
        self.W = max(int(width), px(380))
        self.cv = tk.Canvas(parent, bg=BG, highlightthickness=0, bd=0, width=self.W, height=10)
        self.pad = px(22)
        self.n = 0

    # ---------------------------------------------------------------- primitives
    def _tag(self):
        self.n += 1
        return f"t{self.n}"

    @staticmethod
    def _jp_row(page, w, key):
        """Latest Japanese-site price for this date pair (only while it's recent)."""
        if not key:
            return None
        for r in page.app.db.latest(w["id"], 600):
            if r["source"] == "jpsite" and r["key"] == key:
                return r if time.time() - r["ts"] < 3 * 86400 else None
        return None

    @staticmethod
    def _jp_cheaper(r) -> bool:
        try:
            return (json.loads(r["detail"] or "{}").get("diff") or 0) > 0
        except Exception:  # noqa: BLE001
            return False

    def jp_line(self, x, y, r):
        try:
            d = json.loads(r["detail"] or "{}")
        except Exception:  # noqa: BLE001
            d = {}
        diff = d.get("diff") or 0
        yen = f"¥{(d.get('jpy') or 0):,.0f}"
        if diff > 0:
            msg, col = f"일본 사이트 {yen} ≈ {r['price']:,.0f}원  ·  한국 판매가보다 {diff:,.0f}원 쌈", GOOD
        else:
            msg, col = f"일본 사이트 {yen} ≈ {r['price']:,.0f}원  ·  한국 판매가가 {-diff:,.0f}원 더 쌈", FAINT
        tw, th = self.chip(x, y - px(2), "일본가", col, GOOD_BG if diff > 0 else CARD_HI)
        _, mw, _ = self.text(x + tw + px(6), y, msg, 9, col, bold=diff > 0)
        if r["url"]:
            self.link(x + tw + mw + px(14), y, "열기 ›", lambda u=r["url"]: notify.open_url(u), color=ACCENT)
        return y + th + px(8)

    def text(self, x, y, s, size=10, color=TEXT, bold=False, anchor="nw", width=None):
        it = self.cv.create_text(x, y, text=s, font=cfont(size, bold), fill=color, anchor=anchor,
                                 width=width or 0)
        x1, y1, x2, y2 = self.cv.bbox(it)
        return it, x2 - x1, y2 - y1

    def measure(self, s, size=10, bold=False):
        return cfont(size, bold).measure(s)

    def chip(self, x, y, s, fg, bg, size=9):
        f = cfont(size, True)
        w, h = f.measure(s) + px(16), f.metrics("linespace") + px(5)
        self.rounded(x, y, x + w, y + h, px(5), fill=bg, outline="")
        self.cv.create_text(x + w / 2, y + h / 2, text=s, font=f, fill=fg)
        return w, h

    def link(self, x, y, s, cmd, color=MUTED, hover=TEXT, size=9, bold=False, anchor="nw"):
        t = self._tag()
        it = self.cv.create_text(x, y, text=s, font=cfont(size, bold), fill=color, anchor=anchor, tags=(t,))
        self.cv.tag_bind(t, "<Button-1>", lambda _e: cmd())
        self.cv.tag_bind(t, "<Enter>", lambda _e: (self.cv.configure(cursor="hand2"), canvas_tween(self.cv, it, "fill", color, hover)))
        self.cv.tag_bind(t, "<Leave>", lambda _e: (self.cv.configure(cursor=""), canvas_tween(self.cv, it, "fill", hover, color)))
        x1, y1, x2, y2 = self.cv.bbox(it)
        return x2 - x1, y2 - y1

    def button(self, x, y, s, cmd, primary=False, size=9, anchor="nw"):
        f = cfont(size, True)
        w, h = f.measure(s) + px(28), f.metrics("linespace") + px(12)
        if anchor == "ne":
            x -= w
        t = self._tag()
        bg, hov = (ACCENT, ACCENT_HI) if primary else (CARD, CARD_HI)
        down = anim.mix(bg, "#000000", 0.18) if primary else LINE
        r = self.rounded(x, y, x + w, y + h, px(8), fill=bg, outline="" if primary else LINE, width=1, tags=(t,))
        self.cv.create_text(x + w / 2, y + h / 2, text=s, font=f, fill="#ffffff" if primary else TEXT, tags=(t,))

        def click(_e):
            canvas_tween(self.cv, r, "fill", down, hov, 220)     # quick press flash, then the action
            self.cv.after(70, cmd)
        self.cv.tag_bind(t, "<Button-1>", click)
        self.cv.tag_bind(t, "<Enter>", lambda _e: (self.cv.configure(cursor="hand2"), canvas_tween(self.cv, r, "fill", bg, hov)))
        self.cv.tag_bind(t, "<Leave>", lambda _e: (self.cv.configure(cursor=""), canvas_tween(self.cv, r, "fill", hov, bg)))
        return w, h

    def hline(self, x1, x2, y):
        self.cv.create_line(x1, y, x2, y, fill=LINE, width=max(1, px(1)))

    def toggle(self, x, y, on, cmd):
        w, h = px(34), px(18)
        t = self._tag()
        self.cv.create_oval(x, y, x + h, y + h, fill=ACCENT if on else LINE, width=0, tags=(t,))
        self.cv.create_oval(x + w - h, y, x + w, y + h, fill=ACCENT if on else LINE, width=0, tags=(t,))
        self.cv.create_rectangle(x + h / 2, y, x + w - h / 2, y + h, fill=ACCENT if on else LINE, width=0, tags=(t,))
        kx = x + w - h + px(2) if on else x + px(2)
        self.cv.create_oval(kx, y + px(2), kx + h - px(4), y + h - px(2), fill="#ffffff", width=0, tags=(t,))
        self.cv.tag_bind(t, "<Button-1>", lambda _e: cmd())
        self.cv.tag_bind(t, "<Enter>", lambda _e: self.cv.configure(cursor="hand2"))
        self.cv.tag_bind(t, "<Leave>", lambda _e: self.cv.configure(cursor=""))
        return w, h

    def rounded(self, x1, y1, x2, y2, r, **kw):
        pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2,
               x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
        return self.cv.create_polygon(pts, smooth=True, **kw)

    # ---------------------------------------------------------------- blocks
    def legs(self, x, y, legs, prices=None, maxw=None, compact=False):
        if not legs:
            return y
        lab_w = max(self.measure("가는 편", 9), self.measure("오는 편", 9)) + px(14)
        names = [f"{(l.get('flight') or '편명 미확인')}  {l.get('airline', '')}" for l in legs]
        name_w = max(self.measure(n, 10, True) for n in names) + px(18)
        times = []
        for l in legs:
            dep, arr = l.get("dep", ""), l.get("arr", "")
            plus = " +1" if dep[:10] and arr[:10] and arr[:10] != dep[:10] else ""
            times.append(f"{date_txt(dep[:10])}  {dep[11:16]} {l.get('from', '')}  →  {arr[11:16]}{plus} {l.get('to', '')}")
        time_w = max(self.measure(t, 10, True) for t in times) + px(22)
        price_w = self.measure("000,000원", 10, True) if prices else 0
        stacked = bool(maxw) and lab_w + name_w + time_w + price_w > maxw
        for i, l in enumerate(legs):
            self.text(x, y + px(1), "가는 편" if i == 0 else "오는 편", 9, FAINT)
            fl = l.get("flight") or "편명 미확인"
            _, fw, h0 = self.text(x + lab_w, y, fl, 10, TEXT if l.get("flight") else FAINT, True)
            _, aw, _ = self.text(x + lab_w + fw + px(8), y, l.get("airline", ""), 10, MUTED)
            if stacked:     # narrow: price after the name, times on their own line
                if prices and i < len(prices) and prices[i] is not None:
                    self.text(x + lab_w + fw + aw + px(20), y, fmt(prices[i]), 10, TEXT, True)
                y += h0 + px(2)
                _, _, h = self.text(x + lab_w, y, times[i], 10, TEXT, True)
            else:
                _, _, h = self.text(x + lab_w + name_w, y, times[i], 10, TEXT, True)
                if prices and i < len(prices) and prices[i] is not None:
                    self.text(x + lab_w + name_w + time_w, y, fmt(prices[i]), 10, TEXT, True)
            if compact:                       # simple card: flight and times only
                if l.get("stops"):
                    self.text(x + lab_w + (0 if stacked else name_w + time_w + price_w + px(8)), y + (h if stacked else 0),
                              f"{l['stops']}회 경유", 9, WARN)
                    y += h if stacked else 0
                y += h + px(5)
                continue
            y += h + px(2)
            stops = "직항" if not l.get("stops") else f"{l['stops']}회 경유"
            m = l.get("dur_min")
            dur = f" · {int(m) // 60}시간 {int(m) % 60:02d}분" if m else ""
            _, sw, h2 = self.text(x + lab_w, y, f"{stops}{dur}", 9, FAINT)
            ptxt, pcol = pitch_short(l)
            if ptxt:
                self.text(x + lab_w + sw + px(14), y, ptxt, 9, pcol, True)
            y += h2 + px(8)
        return y

    def date_head(self, x, y, dep, ret, note, maxw):
        """The first thing to read in a block: the travel dates, large, with nights and days to go."""
        def one(v):
            try:
                d = dt.date.fromisoformat(v)
                return f"{d.month}/{d.day}", f"({WEEKDAYS[d.weekday()]})", d
            except (TypeError, ValueError):
                return v or "", "", None
        cx, h, d1, d2 = x, 0, None, None
        for i, v in enumerate([dep] + ([ret] if ret else [])):
            if i:
                _, w_, _ = self.text(cx + px(8), y + px(1), "→", 13, FAINT)
                cx += w_ + px(16)
            md, wd, d_ = one(v)
            if i == 0:
                d1 = d_
            else:
                d2 = d_
            _, w_, h = self.text(cx, y, md, 15, TEXT, True)
            cx += w_ + px(3)
            wcol = "#7aa7ff" if d_ and d_.weekday() == 5 else ("#ff7b7b" if d_ and d_.weekday() == 6 else MUTED)
            _, w2, _ = self.text(cx, y + px(4), wd, 10, wcol, True)
            cx += w2
        cx += px(12)
        chips = []
        if d1 and d2:
            n = (d2 - d1).days
            chips.append((f"{n}박 {n + 1}일" if n else "당일", MUTED, CARD_HI))
        elif d1 and not ret:
            chips.append(("편도", MUTED, CARD_HI))
        if d1:
            left = (d1 - dt.date.today()).days
            if left >= 0:
                chips.append((f"D-{left}" if left else "오늘 출발", WARN if left <= 14 else MUTED,
                              WARN_BG if left <= 14 else CARD_HI))
        for c in chips:
            w_, _ = self.chip(cx, y + px(3), *c)
            cx += w_ + px(6)
        if note:
            if cx + px(8) + self.measure(note, 9) <= x + maxw:
                self.text(cx + px(8), y + px(6), note, 9, FAINT)
            else:
                _, _, nh = self.text(x, y + h + px(2), note, 9, FAINT)
                h += nh + px(2)
        return y + h + px(8)

    def price_line(self, x, y, price, dates, key, normal=TEXT):
        nz = i18n.NO_YEN
        it, pw, ph = self.text(x, y, nz + fmt(price), 20, normal, True)
        if i18n.lang() == "ja" and i18n.FX["rate"]:      # yen next to the big won price
            yit, yw, _ = self.text(x + pw + px(10), y + ph - px(26), f"≈ {i18n.yen(price)}", 13, TEXT, True)
            pw += px(10) + yw
        else:
            yit = None
        prev = self.page.shown.get(key)
        self.page.shown[key] = price
        if prev is not None and abs(prev - price) >= 1:
            steps = max(1, 520 // anim.FRAME_MS)
            col = GOOD if price < prev else BAD

            def roll(i=1):
                v = prev + (price - prev) * anim.ease_out(i / steps)
                try:
                    if yit:
                        self.cv.itemconfigure(yit, text=f"≈ {i18n.yen(v if i < steps else price)}")
                    self.cv.itemconfigure(it, text=nz + fmt(v if i < steps else price),
                                          fill=anim.mix(col, normal, max(0, (i - steps * 0.4) / (steps * 0.6))))
                except tk.TclError:
                    return
                if i < steps:
                    self.cv.after(anim.FRAME_MS, roll, i + 1)
            roll()
        dw = self.text(x + pw + px(12), y + ph - px(26), dates, 11, MUTED)[1] if dates else -px(12)
        return x + pw + px(12) + dw + px(14), y + ph - px(26), ph

    GRADE_STYLE = {5: ("#ffffff", "#16a34a"), 4: (GOOD, GOOD_BG), 3: (TEXT, CARD_HI), 2: (WARN, WARN_BG),
                   1: ("#ffffff", "#dc2626"), 0: (MUTED, CARD_HI)}
    SEG = ["#22c55e", "#84cc16", "#eab308", "#f97316", "#ef4444"]

    def grade_for(self, r, d):
        """Verdict for a stored best/combo row, computed from its own 30-day history."""
        from . import detector
        db = self.app.db
        hist = [h for h in db.history(self.w["id"], r["key"], r["source"]) if h["ts"] < r["ts"] - 1]
        gp = d.get("gprior") or {}
        return detector.price_grade(r["price"], hist, db.all_time_min(self.w["id"], r["key"], r["source"], before=r["ts"] - 1),
                                    d.get("expected"), d.get("flag"), d.get("drop_prob"), gp.get("typical"),
                                    gp.get("history"))

    def verdict(self, x, y, g, maxw=None):
        """Big pill: 무조건 사세요 / 싸요 / 평범 / 조금 비싸요 / 비싸요, plus the reason."""
        if not g:
            return y
        fg, bg_ = self.GRADE_STYLE[g["grade"]]
        f = cfont(11, True)
        w, h = f.measure(g["label"]) + px(22), f.metrics("linespace") + px(8)
        r_ = self.rounded(x, y, x + w, y + h, px(6), fill=bg_, outline="")
        self.cv.create_text(x + w / 2, y + h / 2, text=g["label"], font=f, fill=fg)
        _, _, th = self.text(x + w + px(10), y + (h - cfont(9).metrics("linespace")) / 2, g["reason"], 9, MUTED,
                             width=max(px(140), (maxw or px(600)) - w - px(10)))
        if g["grade"] == 5:
            self._pulse_rect(r_, bg_)
        return y + max(h, th) + px(10)

    def gauge(self, x, y, g, width=None):
        """싸다 ━━━●━━ 비싸다 bar with the usual price marked."""
        if not g or g.get("pos") is None:
            return y
        W = width or px(300)
        bh = px(6)
        n = len(self.SEG)
        seg = W / n
        for i, c in enumerate(self.SEG):
            self.cv.create_rectangle(x + i * seg + (1 if i else 0), y, x + (i + 1) * seg - 1, y + bh, fill=c, width=0)
        # usual price tick
        tx = x + W * 0.5
        self.cv.create_line(tx, y - px(3), tx, y + bh + px(3), fill=TEXT, width=max(1, px(1)))
        mx = x + W * g["pos"]
        rr = px(7)
        self.cv.create_oval(mx - rr, y + bh / 2 - rr, mx + rr, y + bh / 2 + rr, fill=TEXT, outline=CARD, width=px(2))
        ly = y + bh + px(6)
        self.text(x, ly, "싸다", 8, FAINT)
        self.text(x + W, ly, "비싸다", 8, FAINT, anchor="ne")
        _, _, h = self.text(tx, ly, f"평소 {fmt(g['ref'])}", 8, MUTED, anchor="n")
        return ly + h + px(8)

    def _pulse_rect(self, item, base):
        def step(i=0):
            if not self.cv.winfo_exists() or not self.cv.type(item):
                return
            k = (1 + __import__("math").sin(i / 9)) / 2
            self.cv.itemconfigure(item, fill=anim.mix(base, "#22c55e", k * 0.6))
            if i < 400:
                self.cv.after(40, step, i + 1)
        step()

    def bag_label(self, extra):
        if not self.w.get("include_bag") or "bag" not in (extra or {}):
            return "수하물 별도", MUTED, CARD_HI
        if not extra.get("bag"):
            return "수하물 포함 운임", GOOD, GOOD_BG
        est = " 추정" if not extra.get("bag_known", True) else ""
        return f"수하물 +{extra['bag']:,.0f}원{est} 포함", WARN, WARN_BG

    def bag_chip(self, x, y, extra):
        return self.chip(x, y, *self.bag_label(extra))

    def chips_after_price(self, x0, maxw, cx, cy, ph, chips):
        """Put chips after the dates on the price row; whatever does not fit goes on the next row.
        Returns the extra height used."""
        extra_h = 0
        for t, fg, bg_ in chips:
            w_ = cfont(9, True).measure(t) + px(14)
            if cx + w_ > x0 + maxw and not extra_h:
                cx, cy = x0, cy + px(34)
                extra_h = px(30)
            cw, _ = self.chip(cx, cy + px(2), t, fg, bg_)
            cx += cw + px(8)
        return extra_h

    def offer(self, x, y, maxw, r, d, caption, links_):
        ex = d.get("extra") or {}
        y = self.date_head(x, y, r["depart"], r["ret"],
                           f"{caption}  ·  {seller_txt(d.get('source'), d.get('agent'))}  ·  {ago(r['ts'])}", maxw)
        g = self.grade_for(r, d)
        y = self.verdict(x, y + px(4), g, maxw)
        cx, cy, ph = self.price_line(x, y, r["price"], "", f"{self.w['id']}|{r['key']}|offer")
        y += self.chips_after_price(x, maxw, cx, cy, ph, [self.bag_label(ex)])
        y += ph + px(2)
        url = r["url"] or links_["스카이스캐너"]
        more_k = f"{self.w['id']}|{r['key']}|more"
        more = more_k in self.page.expanded
        if more:
            y = self.gauge(x, y + px(12), g, min(px(340), maxw))
        y = self.legs(x, y + px(10 if not more else 4), ex.get("legs"), maxw=maxw, compact=not more)
        hol = holidays_kr_jp.trip_text(r["depart"], r["ret"]) if r.get("depart") else None
        if more:
            if "bag" in ex and ex.get("bag"):
                y = self.info_line(x, y, maxw, "운임", f"{ex['base']:,.0f}원 + 위탁수하물 {ex['bag']:,.0f}원")
            if hol:
                y = self.info_line(x, y, maxw, "공휴일", hol)
            y = self.insights(x, y + px(2), maxw, d, url)
        bw, bh = self.button(x, y + px(2), "예약하기", lambda u=url: webbrowser.open(u), True)
        n_more = sum(bool(v) for v in (d.get("signal"), d.get("deadline"), d.get("selling"), d.get("relax"), d.get("fuel"), d.get("drop_prob"), d.get("weekday"), d.get("alt"),
                                       d.get("suspect"), True,
                                       d.get("value_pick"), d.get("nearby"), hol))
        lx = x + bw + px(18)
        if n_more:
            mw, _ = self.link(lx, y + px(9), f"자세히 {'▴' if more else '▾'}", lambda k=more_k: self.page._toggle_alts(k),
                              MUTED, TEXT, 9, True)
            lx += mw + px(18)
        alts = [a for a in d.get("alts") or [] if a.get("price") != r["price"] or a.get("url") != r["url"]]
        if alts:
            k = f"{self.w['id']}|{r['key']}"
            open_ = k in self.page.expanded
            self.link(lx, y + px(9), f"다른 항공편 {len(alts)}개 {'▴' if open_ else '▾'}",
                      lambda k=k: self.page._toggle_alts(k), MUTED, TEXT, 9, True)
            y += bh + px(6)
            if open_:
                y = self.alts(x, y + px(8), alts)
        else:
            y += bh + px(6)
        return y

    def party_line(self, x, y, maxw, pt):
        if pt["diff"] <= 2000:
            return self.info_line(x, y, maxw, f"{pt['n']}명", f"{pt['n']}명이 예약해도 1인당 같은 가격이에요")
        _, lw, lh = self.text(x, y, f"{pt['n']}명 주의", 9, WARN, True)
        txt = (f"{pt['n']}명이면 1인당 {pt['per_person']:,.0f}원 (+{pt['diff']:,.0f}원)"
               + ("" if pt["same_flight"] else " · 이 항공편은 좌석 부족") + " · 특가석이 얼마 안 남았을 수 있어요")
        _, _, th = self.text(x + lw + px(10), y, txt, 9, WARN, width=max(px(120), maxw - lw - px(10)))
        return y + max(lh, th) + px(6)

    def best_hint(self, x, y, maxw, d):
        """Collapsed card: only the single most useful money-saving hint."""
        pt = d.get("party")
        if pt and pt["diff"] > 2000:
            return self.party_line(x, y, maxw, pt)
        cands = []
        if d.get("alt"):
            al = d["alt"]
            cands.append((al["save"], "대체 공항", f"{al['name']}({al['code']}) {al['side']}이면 이동비 포함 {al['save']:,.0f}원 저렴",
                          "예약하기 ›", lambda u=al.get("url"): webbrowser.open(u)))
        if d.get("nearby"):
            nb = d["nearby"]
            cands.append((nb["save"], "주변 날짜", f"{date_txt(nb['dep'], nb['ret'])} 이면 약 {nb['save']:,.0f}원 저렴",
                          "열기 ›", lambda u=nb.get("url"): webbrowser.open(u)))
        if not cands:
            return y
        _, lab, txt, link, cmd = max(cands, key=lambda c: c[0])
        return self.info_line(x, y, maxw, lab, txt, link, cmd)

    def alts(self, x, y, alts):
        heads = ["가격", "가는 편", "오는 편", "좌석", "수하물", ""]
        rows = []
        for a in alts:
            legs = a.get("legs") or []

            def cell(l):
                return f"{l.get('flight') or l.get('airline', '')}  {l.get('dep', '')[11:16]}" if l else "-"
            p = airlines.pitch(legs[0]) if legs else {}
            if not self.w.get("include_bag") or a.get("bag") is None:
                bt, bc = "별도", FAINT
            elif not a.get("bag"):
                bt, bc = "포함", GOOD
            else:
                bt, bc = f"+{a['bag']:,.0f}", WARN
            rows.append((a, [(fmt(a["price"]), TEXT, True, 10), (cell(legs[0] if legs else None), TEXT, False, 9),
                             (cell(legs[1] if len(legs) > 1 else None), TEXT, False, 9),
                             ((p.get("label", "-") + ("" if p.get("source") == "google" else "*")) if p else "-",
                              PITCH_COLOR.get(p.get("label"), FAINT) if p else FAINT, True, 9),
                             (bt, bc, True, 9)]))
        colw = [self.measure(h, 8) for h in heads[:5]]
        for _, cells in rows:
            for i, (s_, _, b, sz) in enumerate(cells):
                colw[i] = max(colw[i], self.measure(s_, sz, b))
        xs = [x]
        for cw in colw:
            xs.append(xs[-1] + cw + px(16))
        for i, h in enumerate(heads[:5]):
            self.text(xs[i], y, h, 8, FAINT)
        y += px(20)
        for a, cells in rows:
            hmax = 0
            for i, (s_, col, b, sz) in enumerate(cells):
                _, _, h = self.text(xs[i], y, s_, sz, col, b)
                hmax = max(hmax, h)
            if a.get("url"):
                self.link(xs[5], y, "예약하기 ›", lambda u=a["url"]: webbrowser.open(u), ACCENT, ACCENT_HI, 9, True)
            y += hmax
            air = " / ".join(dict.fromkeys(l.get("airline", "") for l in a.get("legs") or [] if l.get("airline")))
            _, _, h = self.text(x, y, f"{air}  ·  {seller_txt(a.get('source'), a.get('agent'))}", 8, FAINT)
            y += h + px(8)
        _, _, h = self.text(x, y, "좌석 * 항공사 기준 추정  ·  가는 편/오는 편은 편명과 출발 시각", 8, FAINT)
        return y + h + px(4)

    def combo(self, x, y, maxw, cal, combo, rt, links_):
        w = self.w
        if combo:
            d = self.page._detail(combo)
            o_, b_ = d.get("out") or {}, d.get("back") or {}
            oe, be = o_.get("extra") or {}, b_.get("extra") or {}
            src_names = {"naver": "네이버", "google": "구글", "skyscanner": "스카이스캐너"}
            via = " + ".join(dict.fromkeys(src_names.get(k, k) for k in (d.get("sources") or ["naver"])))
            y = self.date_head(x, y, combo["depart"], combo["ret"],
                               f"편도 2장 조합  ·  {via}  ·  {ago(combo['ts'])}", maxw)
            g = self.grade_for(combo, d)
            y = self.verdict(x, y + px(4), g, maxw)
            cx, cy, ph = self.price_line(x, y, combo["price"], "", f"{w['id']}|{combo['key']}|combo")
            bag = {"base": oe.get("base", 0) + be.get("base", 0), "bag": (oe.get("bag") or 0) + (be.get("bag") or 0),
                   "bag_known": oe.get("bag_known", True) and be.get("bag_known", True)} if "bag" in oe else {}
            chips = [self.bag_label(bag)]
            if rt:
                diff = rt["price"] - combo["price"]
                if diff > 0:
                    chips.append((f"왕복보다 {diff:,.0f}원 저렴", GOOD, GOOD_BG))
                elif diff < 0:
                    chips.append((f"왕복보다 {-diff:,.0f}원 비쌈", FAINT, CARD))
            y += self.chips_after_price(x, maxw, cx, cy, ph, chips)
            y += ph + px(2)
            legs = (oe.get("legs") or [])[:1] + (be.get("legs") or [])[:1]
            y = self.legs(x, y + px(10), legs, [o_.get("price"), b_.get("price")], maxw=maxw, compact=True)
            bw, bh = self.button(x, y + px(2), "가는 편 예약", lambda: webbrowser.open(d.get("out_url") or links_["네이버"]), True)
            self.button(x + bw + px(8), y + px(2), "오는 편 예약", lambda: webbrowser.open(d.get("back_url") or links_["네이버"]), True)
            return y + bh + px(6)
        d = self.page._detail(cal)
        y = self.date_head(x, y, cal["depart"], cal["ret"], f"편도 2장 조합  ·  날짜 캘린더 최저가  ·  {ago(cal['ts'])}", maxw)
        cx, cy, ph = self.price_line(x, y, cal["price"], "", f"{w['id']}|{cal['key']}|cal")
        self.chip(cx, cy + px(2), "시간대·수하물 확인 전", WARN, WARN_BG)
        y += ph + px(10)
        for lab, date_, price, url in (("가는 편", cal["depart"], d.get("out"), d.get("out_url")),
                                       ("오는 편", cal["ret"], d.get("back"), d.get("back_url"))):
            self.text(x, y + px(1), lab, 9, FAINT)
            self.text(x + px(60), y, date_txt(date_), 10, MUTED)
            _, _, h = self.text(x + px(150), y, fmt(price), 10, TEXT, True)
            if url:
                self.link(x + px(250), y, f"{lab} 예약 ›", lambda u=url: webbrowser.open(u), ACCENT, ACCENT_HI, 9, True)
            y += h + px(6)
        _, _, h = self.text(x, y + px(4), "네이버를 켜 두면 다음 확인부터 시간대·직항·수하물 조건을 적용한 편도 가격으로 바뀌어요.",
                            9, FAINT, width=maxw)
        return y + h + px(10)

    def pick(self, x, left_w, main, other, label, other_row, main_row, key):
        """Simple card: show the cheaper option in full; the other one is a single line that opens on click."""
        k = f"{self.w['id']}|{key}|other"

        def block(yy):
            yy = main(yy)
            if not other:
                return yy
            open_ = k in self.page.expanded
            diff = other_row["price"] - main_row["price"]
            tail = f"{diff:,.0f}원 비쌈" if diff > 0 else ("같은 가격" if diff == 0 else f"{-diff:,.0f}원 쌈")
            yy += px(8)
            _, lw, lh = self.text(x, yy + px(4), f"{label} {fmt(other_row['price'])}", 9, MUTED, True)
            _, tw, _ = self.text(x + lw + px(8), yy + px(4), f"· {tail}", 9, FAINT)
            self.link(x + lw + tw + px(20), yy + px(4), "접기 ▴" if open_ else "보기 ▾",
                      lambda: self.page._toggle_alts(k), MUTED, TEXT, 9, True)
            yy += lh + px(10)
            if open_:
                self.hline(x, x + left_w, yy + px(4))
                yy = other(yy + px(16))
            return yy
        return block

    # ---------------------------------------------------------------- whole card
    def draw(self):
        w, page, db = self.w, self.page, self.app.db
        running = self.app.sched.running_id == w["id"]
        pad, W = self.pad, self.W
        bg = self.rounded(1, 1, W - 1, 100, px(14), fill=CARD, outline=ACCENT if running else LINE, width=1)
        if not running:                           # the card's edge lights up under the pointer
            self.cv.bind("<Enter>", lambda _e: canvas_tween(self.cv, bg, "outline", LINE, "#3b404b", 160))
            self.cv.bind("<Leave>", lambda _e: canvas_tween(self.cv, bg, "outline", "#3b404b", LINE, 220))
        x, y = pad, pad - px(4)
        tw, th = self.toggle(x, y + px(3), w["enabled"], lambda: page._toggle(w))
        _, nw, nh = self.text(x + tw + px(10), y, w["name"], 13, TEXT if w["enabled"] else FAINT, True)
        sx = x + tw + px(10) + nw + px(12)
        if w["id"] in self.app.sched.pending:
            self.text(sx, y + px(5), "대기 중", 9, FAINT, True)
        if running:
            dot, _, _ = self.text(sx, y + px(4), "●", 9, ACCENT, True)
            self.text(sx + px(14), y + px(5), "확인 중", 9, ACCENT, True)
            self._pulse(dot)
        rx = W - pad
        dw, _ = self.link(rx, y + px(5), "삭제", lambda: page._delete(w), FAINT, BAD, anchor="ne")
        ew, _ = self.link(rx - dw - px(16), y + px(5), "편집", lambda: WatchEditor(self.app, w), MUTED, TEXT, anchor="ne")
        cw_ = 0
        if PriceCalendar.available(self.app, w):
            cw_, _ = self.link(rx - dw - ew - px(32), y + px(5), "달력", lambda: PriceCalendar(self.app, w), MUTED, TEXT,
                               anchor="ne")
            cw_ += px(16)
        if not w.get("archived"):
            self.button(rx - dw - ew - cw_ - px(32), y, "지금 확인", lambda: page._run(w), anchor="ne")
        y += max(nh, th) + px(8)

        if w.get("archived"):
            past = ", ".join(date_txt(p[0], p[1] if len(p) > 1 else "") for p in (w.get("past_pairs") or [])[-3:])
            y += px(6)
            _, _, h_ = self.text(x, y, "출발일이 지나 보관됨" + (f" · {past}" if past else "")
                                 + " · 편집에서 새 날짜를 넣으면 다시 감시해요", 9, FAINT)
            y += h_ + pad
            H = y
            self.cv.coords(bg, *self._round_pts(1, 1, W - 1, H - 1, px(14)))
            self.cv.configure(height=H)
            return self.cv
        cond = [f"{city_name(w['origin'])} → {city_name(w['destination'])}",
                "상시 감시" if w["mode"] == "flex" else "날짜 지정", self._interval_txt(),
                "수하물 포함" if w.get("include_bag") else "수하물 제외"]
        try:
            for se in self.app.engine.season_for(w)[:1]:
                cond.append(f"{se['airline']} {se['label']} {'진행 중' if se['active'] else '곧 시작'} · 더 자주 확인")
        except Exception:  # noqa: BLE001
            pass
        adj = float(((self.app.s.get("tune") or {}).get(w["id"]) or {}).get("adj", 0))
        if adj and int(w.get("alerts_target", 4) or 0):
            cond.append(f"특가 기준 {float(w['deal_pct']) + adj:g}% (자동)")
        _, _, h = self.text(x, y, "  ·  ".join(cond), 9, FAINT, width=W - 2 * pad)
        y += h + px(14)
        lv = page.live.get(w["id"])
        if lv and self.app.sched.running_id == w["id"]:
            y = self.live_strip(x, y, W - 2 * pad, lv) + px(4)
        self.hline(x, W - pad, y)
        y += px(16)

        from . import chart
        series = chart.watch_series(db, w)
        has_chart = any(series.values())
        chart_w, chart_h = (px(380), px(160)) if has_chart else (0, 0)
        narrow = (not has_chart) or page.narrow or (W - 2 * pad - chart_w - px(28)) < px(660)
        left_w = W - 2 * pad if narrow else W - 2 * pad - chart_w - px(28)
        top = y
        blocks = []
        if w["mode"] == "flex":
            rt = next(iter(page._latest(w, "best").values()), None)
            cal = next(iter(page._latest(w, "calendar").values()), None)
            combo = next(iter(page._latest(w, "combo").values()), None)
            if combo and cal and combo["ts"] < cal["ts"] - 3600:
                combo = None
            rt_fn = cb_fn = None
            if rt:
                lk = all_links(w["origin"], w["destination"], rt["depart"], rt["ret"], w["adults"])
                rt_fn = lambda yy: self.offer(x, yy, left_w, rt, page._detail(rt), "왕복 최저가", lk)  # noqa: E731
            if cal or combo:
                ref = combo or cal
                lk2 = all_links(w["origin"], w["destination"], ref["depart"], ref["ret"], w["adults"])
                cb_fn = lambda yy: self.combo(x, yy, left_w, cal, combo, rt, lk2)  # noqa: E731
            if rt_fn and cb_fn and combo:
                if combo["price"] < rt["price"]:
                    blocks.append(self.pick(x, left_w, cb_fn, rt_fn, "왕복", rt, combo, "flex"))
                else:
                    blocks.append(self.pick(x, left_w, rt_fn, cb_fn, "편도 2장 조합", combo, rt, "flex"))
            else:
                blocks += [f for f in (rt_fn, cb_fn) if f]
            jp = self._jp_row(page, w, rt["key"] if rt else None)
            if jp and blocks and self._jp_cheaper(jp):
                last = blocks[-1]
                blocks[-1] = lambda yy, jp=jp, last=last: self.jp_line(x, last(yy) + px(6), jp)  # noqa: E731
            if not blocks:
                blocks.append(lambda yy: yy + self.text(x, yy, "아직 확인 전이에요. '지금 확인'을 누르면 바로 조회해요.", 10, MUTED)[2] + px(6))
        else:
            latest = page._latest(w, "best")
            combos = page._latest(w, "combo")
            for p_ in w.get("date_pairs", []):
                dep, ret = p_[0], (p_[1] if len(p_) > 1 else "")
                key = f"{dep}|{ret}" + ("|bag" if w.get("include_bag") else "")
                r = latest.get(key)
                c = combos.get(key) if ret else None
                if c and r and c["ts"] < r["ts"] - 3600:
                    c = None                       # stale (that run's one-way check failed)
                lk = all_links(w["origin"], w["destination"], dep, ret, w["adults"])
                pair, rt_fn = [], None
                if r:
                    rt_fn = lambda yy, r=r, lk=lk: self.offer(x, yy, left_w, r, page._detail(r),  # noqa: E731
                                                              "왕복 최저가" if r["ret"] else "편도 최저가", lk)
                    pair.append(rt_fn)
                if c:
                    cb = lambda yy, c=c, r=r, lk=lk: self.combo(x, yy, left_w, None, c, r, lk)  # noqa: E731
                    if not r:
                        pair.append(cb)
                    elif c["price"] < r["price"]:
                        pair = [self.pick(x, left_w, cb, rt_fn, "왕복", r, c, key)]
                    else:
                        pair = [self.pick(x, left_w, rt_fn, cb, "편도 2장 조합", c, r, key)]
                jp = self._jp_row(page, w, key)
                if jp and r and pair and self._jp_cheaper(jp):
                    last = pair[-1]
                    pair[-1] = lambda yy, jp=jp, last=last: self.jp_line(x, last(yy) + px(6), jp)  # noqa: E731
                if not pair:
                    pair.append(lambda yy, dep=dep, ret=ret: yy + self.text(x, yy, f"{date_txt(dep, ret)}   아직 확인 전", 10, FAINT)[2] + px(6))
                blocks += pair
        for i, blk in enumerate(blocks):
            if i:
                y += px(10)
                self.hline(x, x + left_w, y)
                y += px(16)
            y = blk(y)

        # chart (only once there is something to draw)
        if has_chart:
            y = self._chart(x, y, top, W, pad, narrow, chart_w, chart_h, series)
        y = self._footer(x, y, W, pad)
        H = y + pad
        self.cv.coords(bg, *self._round_pts(1, 1, W - 1, H - 1, px(14)))
        self.cv.configure(height=H)
        if w["id"] in page.just_done:
            page.just_done.discard(w["id"])
            canvas_tween(self.cv, bg, "outline", GOOD, LINE, 1100)
        return self.cv

    def _chart(self, x, y, top, W, pad, narrow, chart_w, chart_h, series):
        from . import chart
        w, page = self.w, self.page
        key = (w["id"], repr(series), i18n.lang(), chart_w, chart_h, UI["s"], dt.date.today())
        photo = _CHART_CACHE.get(key)
        if photo is None:
            try:
                fc = chart.watch_forecast(w, series, self.page.app.engine.rise_curve(), self.page.app.engine.is_peak)
            except Exception:  # noqa: BLE001
                fc = None
            img = chart.render(series, size=(380, 160), compact=True, bg=(21, 23, 28), tr=chart_tr(),
                               scale=max(2, round(UI["s"] * 2)), forecast=fc)
            photo = ImageTk.PhotoImage(img.resize((chart_w, chart_h), Image.LANCZOS))
            if len(_CHART_CACHE) > 24:
                _CHART_CACHE.clear()
            _CHART_CACHE[key] = photo
        page._imgs.append(photo)
        cx0 = x if narrow else W - pad - chart_w
        cy0 = y + px(14) if narrow else top
        _, _, h = self.text(cx0, cy0, "가격 추이 · 최근 30일", 9, FAINT, True)
        t = self._tag()
        self.cv.create_image(cx0, cy0 + h + px(4), image=photo, anchor="nw", tags=(t,))
        self.cv.tag_bind(t, "<Button-1>", lambda _e: ChartWindow(self.app, w))
        self.cv.tag_bind(t, "<Enter>", lambda _e: self.cv.configure(cursor="hand2"))
        self.cv.tag_bind(t, "<Leave>", lambda _e: self.cv.configure(cursor=""))
        chart_bottom = cy0 + h + px(4) + chart_h
        return max(y, chart_bottom) if not narrow else chart_bottom

    def _footer(self, x, y, W, pad):
        w, db = self.w, self.app.db
        logs = [l for l in db.recent_logs(80) if l["watch_id"] == w["id"]][:1]
        if logs:
            y += px(12)
            self.hline(x, W - pad, y)
            y += px(12)
            l0 = logs[0]
            col = {"error": BAD, "warn": WARN}.get(l0["level"], FAINT)
            _, _, h = self.text(x, y, f"마지막 확인 {ago(l0['ts'])}   " + l0["message"].splitlines()[0][:160], 9, col,
                                width=W - 2 * pad)
            y += h
        return y

    def _interval_txt(self):
        base = float(self.w["interval_hours"])
        try:
            eff = self.app.engine.effective_interval(self.w)
        except Exception:  # noqa: BLE001
            eff = base
        return f"{base:g}시간마다" + (f" (지금은 {eff:g}시간)" if abs(eff - base) > 0.05 else "")

    def info_line(self, x, y, maxw, label, text, link=None, cmd=None, color=None):
        """'label  text ...  link ›' with the text wrapped inside the space left for it."""
        _, lw, lh = self.text(x, y, label, 9, ACCENT, True)
        lkw = 0
        if link:
            lkw, _ = self.link(x + maxw, y, link, cmd, ACCENT, ACCENT_HI, 9, True, anchor="ne")
        tx = x + lw + px(10)
        _, _, th = self.text(tx, y, text, 9, color or MUTED, width=max(px(120), x + maxw - tx - (lkw + px(14) if link else 0)))
        return y + max(lh, th) + px(6)

    def live_strip(self, x, y, width, lv):
        """While checking: the cheapest found so far. Replaced (with a flash) whenever a cheaper one appears."""
        f = cfont(10, True)
        h = f.metrics("linespace") + px(14)
        rect = self.rounded(x, y, x + width, y + h, px(8), fill="#2a1a12", outline="")
        txt = (f"지금까지 최저  {lv['price']:,.0f}원  ·  {SOURCE_LABEL.get(lv['source'], lv['source'])}"
               + (f" {lv['agent']}" if lv.get("agent") and lv["agent"] not in SOURCE_LABEL.values() else "")
               + (f"  ·  {date_txt(lv['dep'], lv.get('ret') or '')}" if lv.get("dep") else "")
               + (f"  ·  {lv['flight']}" if lv.get("flight") else "") + "  ·  계속 찾는 중")
        self.cv.create_text(x + px(14), y + h / 2, text=txt, font=f, fill=ACCENT, anchor="w")
        if lv.get("_flash"):
            lv["_flash"] = False
            canvas_tween(self.cv, rect, "fill", ACCENT_HI, "#2a1a12", 700)
        return y + h

    def insights(self, x, y, maxw, d, url_fallback):
        """Buy/wait signal, seller warnings, a better-value pick and cheaper nearby dates."""
        ex = d.get("extra") or {}
        chips = []
        if d.get("flag") == "error":
            chips.append(("오류 운임 의심", "#ffffff", BAD, "평소보다 비정상적으로 낮아요. 빨리 확인하세요"))
        elif d.get("flag") == "drop":
            chips.append(("급락", BAD, BAD_BG, ""))
        sg = d.get("signal")
        if sg:
            col = {"good": (GOOD, GOOD_BG), "warn": (WARN, WARN_BG)}.get(sg.get("level"), (MUTED, CARD_HI))
            chips.append((sg["label"], *col, sg.get("reason", "")))
        sl = d.get("selling") or {}
        if sl.get("steps"):
            chips.append(("특가석 줄어드는 중" if sl["steps"] >= 2 else "특가석 빠짐", WARN, WARN_BG, ""))
        if ex.get("agent_is_airline"):
            chips.append(("항공사 직판", GOOD, GOOD_BG, ""))
        elif ex.get("agent_rating"):
            r_ = ex["agent_rating"]
            if ex.get("agent_low"):
                chips.append((f"판매처 평점 {r_:.1f}", BAD, BAD_BG, "판매처 평점 낮음"))
            else:
                chips.append((f"판매처 평점 {r_:.1f}", MUTED, CARD_HI, ""))
        if ex.get("self_transfer"):
            chips.append(("자체 환승", BAD, BAD_BG, ""))
        if chips:
            cx = x
            reason = ""
            for t_, fg, bg_, why in chips:
                w_, h_ = self.chip(cx, y, t_, fg, bg_)
                cx += w_ + px(6)
                reason = reason or why
            first_reason = next((c[3] for c in chips if c[3]), "")
            if first_reason:
                self.text(cx + px(4), y + px(2), first_reason, 9, FAINT)
            y += h_ + px(8)
        if d.get("relax"):
            rx_ = d["relax"]
            y = self.info_line(x, y, maxw, "조건 완화", rx_["text"], "열기 ›" if rx_.get("url") else None,
                               (lambda u=rx_.get("url"): webbrowser.open(u)), color=GOOD)
        if d.get("fuel"):
            y = self.info_line(x, y, maxw, "유류할증료", d["fuel"]["text"], color=WARN if d["fuel"]["up"] else None)
        if ex.get("fees"):
            y = self.info_line(x, y, maxw, "추가 비용", f"결제 단계 비용 {ex['fees']:,}원 포함 ({ex.get('fees_txt', '')})")
        dl = d.get("deadline")
        if dl:
            y = self.info_line(x, y, maxw, "마지노선", dl["text"], color=WARN if 0 <= dl["days_until"] <= 7 else None)
        if sl.get("text"):
            y = self.info_line(x, y, maxw, "특가석", sl["text"], color=WARN)
        if sl.get("prev_text"):
            y = self.info_line(x, y, maxw, "특가석", sl["prev_text"], color=WARN)

        if d.get("suspect"):
            sp = d["suspect"]
            rt_ = f"평점 {sp['rating']:.1f} · " if sp.get("rating") else ""
            y = self.info_line(x, y, maxw, "제외한 가격",
                               f"{sp.get('agent', '')} {sp['price']:,.0f}원 ({rt_}예약할 때 가격이 바뀌는 경우가 많아 최저가에서 뺐어요)")
        dp = d.get("drop_prob")
        if dp:
            y = self.info_line(x, y, maxw, "추가 하락", f"{dp['text']}  ({dp['basis']})")
        wk = d.get("weekday")
        if wk:
            y = self.info_line(x, y, maxw, "요일 패턴", wk["text"])
        al = d.get("alt")
        if al:
            y = self.info_line(x, y, maxw, "대체 공항",
                               f"{al['name']}({al['code']}) {al['side']}  {fmt(al['total'])}  (이동비 약 {al['ground']:,.0f}원 포함 · "
                               f"{al['save']:,.0f}원 저렴 · {al['note']})",
                               "예약하기 ›", lambda u=al.get("url"): webbrowser.open(u))
        vp = d.get("value_pick")
        if vp:
            fl = " / ".join(l.get("flight") or l.get("airline", "") for l in vp.get("legs") or [])
            y = self.info_line(x, y, maxw, "가성비 추천",
                               f"{fl}  {fmt(vp['price'])}  (+{vp['extra_cost']:,.0f}원 · {', '.join(vp.get('why') or [])})",
                               "예약하기 ›", lambda u=vp.get("url") or url_fallback: webbrowser.open(u))
        nb = d.get("nearby")
        if nb:
            y = self.info_line(x, y, maxw, "주변 날짜",
                               f"{date_txt(nb['dep'], nb['ret'])} 이면 약 {nb['save']:,.0f}원 더 저렴 (편도 최저가 기준)",
                               "열기 ›", lambda u=nb.get("url"): webbrowser.open(u))
        return y

    def _round_pts(self, x1, y1, x2, y2, r):
        return [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2,
                x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]

    def _pulse(self, item):
        steps = 30

        def step(i=0):
            k = 0.5 - 0.5 * __import__("math").cos(2 * __import__("math").pi * i / steps)
            try:
                self.cv.itemconfigure(item, fill=anim.mix(ACCENT, "#5a2a1c", k))
            except tk.TclError:
                return
            self.cv.after(45, step, (i + 1) % steps)
        step()


class SmoothScrollFrame(ctk.CTkScrollableFrame):
    """Wheel scrolling eases toward the target instead of jumping 20px per notch."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._target = None
        self._job = None

    def _mouse_wheel_all(self, event):
        if not self.check_if_master_is_canvas(event.widget) or self._shift_pressed:
            return super()._mouse_wheel_all(event)
        cv = self._parent_canvas
        region = cv.bbox("all")
        if not region:
            return
        total = max(region[3] - region[1], 1)
        view = cv.winfo_height()
        if total <= view:
            return
        if sys.platform == "darwin":
            delta = -event.delta * px(8)
        elif sys.platform.startswith("win"):
            delta = -event.delta / 120 * px(110)
        else:
            delta = (-1 if event.num == 4 else 1) * px(110) if getattr(event, "num", None) in (4, 5) else -event.delta
        cur = cv.yview()[0] * total
        base = self._target if self._target is not None else cur
        self._target = min(max(base + delta, 0), total - view)
        if not self._job:
            self._step()

    def _step(self):
        cv = self._parent_canvas
        region = cv.bbox("all")
        if not region or self._target is None:
            self._job = None
            return
        total = max(region[3] - region[1], 1)
        cur = cv.yview()[0] * total
        diff = self._target - cur
        if abs(diff) < 1:
            cv.yview_moveto(self._target / total)
            self._target, self._job = None, None
            return
        cv.yview_moveto((cur + diff * 0.28) / total)
        self._job = self.after(anim.FRAME_MS, self._step)


class WatchesPage(ctk.CTkFrame):
    NARROW = 1040

    def __init__(self, app):
        super().__init__(app.main, fg_color=BG)
        self.app = app
        self.expanded: set[str] = set()
        self.shown: dict[str, float] = {}
        self.just_done: set[str] = set()
        self.live: dict[str, dict] = {}        # watch id -> cheapest found so far in the running check
        self._frac = 0.0                       # drawn progress (eases toward the real one)
        self.narrow = None
        self.wrap = 900
        self._imgs = []
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.pack(fill="x", padx=32, pady=(28, 2))
        label(head, "감시 목록", 20, weight="bold").pack(side="left")
        Btn(head, "+ 감시 추가", self.add, "primary", width=110).pack(side="right")
        self.b_all = Btn(head, "전체 확인", lambda: ProgressWindow.show(self.app) if self.app.sched.busy else self.check_all(),
                         width=96)
        self.b_all.pack(side="right", padx=8)
        sub = tk.Frame(self, bg=BG)
        sub.pack(fill="x", padx=px(32))
        self.l_usage = label(sub, "", 11, FAINT)
        self.l_usage.pack(side="left")
        self.l_busy = T(sub, "", 9, ACCENT, True, bg=BG, cursor="hand2")
        self.l_busy.pack(side="right")
        self.l_busy.bind("<Button-1>", lambda _e: ProgressWindow.show(self.app))
        # thin indeterminate progress line, visible only while checks run
        self.bar = tk.Canvas(self, height=px(2), bg=BG, highlightthickness=0, bd=0)
        self.bar.pack(fill="x", padx=px(32), pady=px((8, 0)))
        self.batch: set[str] = set()
        self._busy_job = None
        self._t = 0
        self.list = SmoothScrollFrame(self, fg_color=BG)
        self.list.pack(fill="both", expand=True, padx=20, pady=(12, 8))
        self._resize_job = None
        self.bind("<Configure>", self._on_resize)

    # ---------------------------------------------------------------- layout
    def _on_resize(self, e):
        if self._resize_job:
            self.after_cancel(self._resize_job)
        self._resize_job = self.after(180, lambda: self._apply_width(self.winfo_width()))

    def _apply_width(self, width):
        if getattr(self.app, "resizing", False):          # still dragging the window edge: wait for release
            self._resize_job = self.after(120, lambda: self._apply_width(self.winfo_width()))
            return
        self._resize_job = None
        narrow = width < px(self.NARROW)
        wrap = max(width - 160, 400)
        if narrow != self.narrow or abs(wrap - self.wrap) > 8:
            self.narrow, self.wrap = narrow, wrap
            self.relayout()

    def relayout(self):
        """Width changed: redraw the existing card canvases at the new width (cheap, no flicker)."""
        cards = getattr(self, "_cards", [])
        if not cards:
            return self.refresh()
        width = self.list._parent_canvas.winfo_width() - px(24)
        if width < 200:
            width = self.winfo_width() - px(64)
        for card in cards:
            if not card.cv.winfo_exists():
                return self.refresh()
            card.cv.delete("all")
            card.W, card.n = max(int(width), px(380)), 0
            card.cv.configure(width=card.W)
            card.draw()

    def add(self):
        WatchEditor(self.app, new_watch())

    def check_all(self):
        ids = [w["id"] for w in self.app.s.watches() if w["enabled"]]
        for wid in ids:
            self.app.sched.run_now(wid, manual=True)
        self.batch |= set(ids)
        self.refresh()
        self.start_busy()

    # ---------------------------------------------------------------- busy animation
    def start_busy(self):
        if not self._busy_job:
            self._t = 0
            self._busy_tick()

    def _busy_tick(self):
        sched = self.app.sched
        if not sched.busy:
            self._busy_job = None
            self.bar.delete("all")
            self._bar_items = None
            self.batch.clear()
            self._frac = 0.0
            self.b_all.configure(text="전체 확인", state="normal")
            anim.tween_color(self.l_busy, "fg", BG, 300)
            self.after(320, lambda: self.l_busy.configure(text="", fg=ACCENT))
            return
        self._t += 1
        w = max(self.bar.winfo_width(), 10)
        hgt = px(3)
        if self.bar.winfo_height() != hgt:
            self.bar.configure(height=hgt)
        if not getattr(self, "_bar_items", None):
            self.bar.delete("all")
            track = self.bar.create_rectangle(0, 0, w, hgt, fill=LINE, width=0)
            fill = self.bar.create_rectangle(0, 0, 0, hgt, fill=ACCENT_HI, width=0)
            glow = [self.bar.create_rectangle(0, 0, 0, hgt, fill=anim.mix(LINE, "#ffffff", 0.05 + 0.1 * i), width=0)
                    for i in range(5)]
            self._bar_items = (track, fill, glow)
        track, fill, glow = self._bar_items
        # real progress: finished watches + the running watch's own step fraction
        total = len(self.batch) or (len(sched.pending) + (1 if sched.running_id else 0))
        left = len([p for p in sched.pending if not self.batch or p in self.batch]) + (1 if sched.running_id else 0)
        done = max(total - left, 0)
        cur = (self.app.progress_frac.get(sched.running_id) or 0.0) if sched.running_id else 0.0
        target = min((done + cur) / max(total, 1), 1.0)
        self._frac += (target - self._frac) * 0.08                      # ease toward it
        self.bar.coords(track, 0, 0, w, hgt)
        self.bar.coords(fill, 0, 0, w * self._frac, hgt)
        # soft highlight gliding over the track (ease in-out, 1.6 s per pass)
        ph = (self._t * anim.FRAME_MS / 1600.0) % 1.0
        k = 0.5 - 0.5 * __import__("math").cos(ph * 3.14159)
        cx = -0.2 * w + k * 1.4 * w
        seg = w * 0.16
        for i, it in enumerate(glow):
            half = seg * (1 - i * 0.18) / 2
            self.bar.coords(it, max(0, cx - half), 0, min(w, cx + half), hgt)
        name = next((x["name"] for x in self.app.s.watches() if x["id"] == sched.running_id), "")
        step = self.app.progress_last.get(sched.running_id, "") if sched.running_id else ""
        txt = (f"{name} · {step}" if step else f"{name} 확인 중") if name else "확인 준비 중"
        if len(txt) > 64:
            txt = txt[:62] + "…"
        if self.l_busy.cget("text") != f"{txt}   {done}/{total}  ›":
            self.l_busy.configure(text=f"{txt}   {done}/{total}  ›")
        bt = f"진행 상황 {done}/{total}"
        if self.b_all.cget("text") != bt:
            self.b_all.configure(text=bt, state="normal")
        self._busy_job = self.after(anim.FRAME_MS, self._busy_tick)

    def update_live(self, wid):
        """Redraw just the running watch's card with the new cheapest-so-far."""
        for card in getattr(self, "_cards", []):
            if card.w["id"] == wid and card.cv.winfo_exists():
                card.cv.delete("all")
                card.n = 0
                card.draw()
                return

    def refresh(self):
        y = self.list._parent_canvas.yview()[0] if self.list.winfo_children() else 0
        for c in self.list.winfo_children():
            c.destroy()
        self._imgs = []
        self._cards = []
        ws = self.app.s.watches()
        tot_g = sum(estimate_monthly(w, ws)["google"] for w in ws if w["enabled"])
        if self.app.s.get("explore_enabled", True):
            tot_g += int(30 * 24 / float(self.app.s.get("explore_hours", 24)))
        tot_a = sum(estimate_monthly(w, ws)["apify_usd"] for w in ws if w["enabled"])
        over = tot_g > SERPAPI_FREE or tot_a > 5
        if not self.app.engine.telegram_ready():
            label(self.list, "텔레그램이 설정되지 않아서 알림이 가지 않아요. 설정 → 텔레그램 알림에서 봇 토큰과 Chat ID를 넣고 "
                             "'테스트 전송'을 눌러 주세요.", 12, WARN, wraplength=700, justify="left").pack(anchor="w", padx=16, pady=(8, 4))
        self.l_usage.configure(
            text=f"감시 {sum(1 for w in ws if w['enabled'])}개 실행 중  ·  예상 월 사용량 구글 {tot_g}/{SERPAPI_FREE}회, Apify ${tot_a:.2f}/$5"
                 + self.app.fx_text(),
            text_color=WARN if over else FAINT)
        active = [w for w in ws if not w.get("archived")]
        past = [w for w in ws if w.get("archived")]
        if not active:
            label(self.list, "감시가 없어요. 오른쪽 위 '+ 감시 추가'로 시작하세요.", 13, MUTED).pack(pady=60)
        for w in active:
            self._card(w)
        if past:
            show = getattr(self, "_show_past", False)
            lk = label(self.list, ("▾ " if show else "▸ ") + f"지난 감시 {len(past)}개 (출발일이 지나 꺼둠, 기록은 남아 있어요)",
                       12, FAINT, cursor="hand2")
            lk.pack(anchor="w", padx=16, pady=(14, 6))
            lk.bind("<Button-1>", lambda e: (setattr(self, "_show_past", not show), self.refresh()))
            if show:
                for w in past:
                    self._card(w)
        self.after(10, lambda: self.list._parent_canvas.yview_moveto(y))

    # ---------------------------------------------------------------- data
    @staticmethod
    def _detail(r):
        try:
            return json.loads(r["detail"]) if r and r.get("detail") else {}
        except ValueError:
            return {}

    def _latest(self, w, source):
        bag = bool(w.get("include_bag"))
        out = {}
        for r in self.app.db.latest(w["id"], 600):
            if r["source"] == source and r["key"].endswith("|bag") == bag:
                out.setdefault(r["key"], r)
        return out

    # ---------------------------------------------------------------- pieces
    def _legs(self, parent, legs, prices=None):
        g = tk.Frame(parent, bg=CARD)
        g.pack(fill="x", pady=px((10, 0)))
        for i, leg in enumerate(legs or []):
            if prices and i < len(prices) and prices[i] is not None:
                T(g, fmt(prices[i]), 10, TEXT, True).grid(row=2 * i, column=3, sticky="e", padx=px((22, 0)))
            r0 = 2 * i
            T(g, "가는 편" if i == 0 else "오는 편", 9, FAINT).grid(row=r0, column=0, sticky="w", padx=px((0, 14)))
            name = tk.Frame(g, bg=CARD)
            name.grid(row=r0, column=1, sticky="w")
            T(name, leg.get("flight") or "편명 미확인", 10, TEXT if leg.get("flight") else FAINT, True).pack(side="left")
            T(name, f"  {leg.get('airline', '')}", 10, MUTED).pack(side="left")
            dep, arr = leg.get("dep", ""), leg.get("arr", "")
            plus = " +1" if dep[:10] and arr[:10] and arr[:10] != dep[:10] else ""
            T(g, f"{date_txt(dep[:10])}  {dep[11:16]} {leg.get('from', '')}  →  {arr[11:16]}{plus} {leg.get('to', '')}",
              10, TEXT, True).grid(row=r0, column=2, sticky="w", padx=px((18, 0)))
            info = tk.Frame(g, bg=CARD)
            info.grid(row=r0 + 1, column=1, columnspan=2, sticky="w", pady=px((1, 6)))
            stops = "직항" if not leg.get("stops") else f"{leg['stops']}회 경유"
            m = leg.get("dur_min")
            dur = f" · {int(m) // 60}시간 {int(m) % 60:02d}분" if m else ""
            T(info, f"{stops}{dur}", 9, FAINT).pack(side="left")
            ptxt, pcol = pitch_short(leg)
            if ptxt:
                T(info, "   ·   ", 9, FAINT).pack(side="left")
                T(info, ptxt, 9, pcol, True).pack(side="left")

    def _alts(self, parent, w, alts):
        g = tk.Frame(parent, bg=CARD)
        g.pack(fill="x", pady=px((10, 0)))
        for c, h in enumerate(["가격", "가는 편", "오는 편", "좌석", "수하물", ""]):
            T(g, h, 8, FAINT).grid(row=0, column=c, sticky="w", padx=px((0, 12)), pady=px((0, 4)))
        r = 1
        for a in alts:
            legs = a.get("legs") or []

            def leg_cell(l):
                if not l:
                    return "-"
                return f"{l.get('flight') or l.get('airline', '')}  {l.get('dep', '')[11:16]}"
            T(g, fmt(a["price"]), 10, TEXT, True).grid(row=r, column=0, sticky="w", padx=px((0, 12)), pady=px((3, 0)))
            T(g, leg_cell(legs[0] if legs else None), 9, TEXT).grid(row=r, column=1, sticky="w", padx=px((0, 12)), pady=px((3, 0)))
            T(g, leg_cell(legs[1] if len(legs) > 1 else None), 9, TEXT).grid(row=r, column=2, sticky="w", padx=px((0, 12)), pady=px((3, 0)))
            p = airlines.pitch(legs[0]) if legs else {}
            T(g, (p.get("label", "-") + ("" if p.get("source") == "google" else "*")) if p else "-", 9,
              PITCH_COLOR.get(p.get("label"), FAINT) if p else FAINT, True).grid(row=r, column=3, sticky="w", padx=px((0, 12)), pady=px((3, 0)))
            if not w.get("include_bag") or a.get("bag") is None:
                bt, bc = "별도", FAINT
            elif not a.get("bag"):
                bt, bc = "포함", GOOD
            else:
                bt, bc = f"+{a['bag']:,.0f}", WARN
            T(g, bt, 9, bc, True).grid(row=r, column=4, sticky="w", padx=px((0, 12)), pady=px((3, 0)))
            if a.get("url"):
                Link(g, "예약하기 ›", lambda u=a["url"]: webbrowser.open(u), ACCENT, ACCENT_HI, 9, True).grid(
                    row=r, column=5, sticky="w", pady=px((3, 0)))
            air = " / ".join(dict.fromkeys(l.get("airline", "") for l in legs if l.get("airline")))
            T(g, f"{air}  ·  {seller_txt(a.get('source'), a.get('agent'))}", 8, FAINT).grid(
                row=r + 1, column=0, columnspan=6, sticky="w", pady=px((0, 3)))
            r += 2
        T(parent, "좌석 * 항공사 기준 추정  ·  가는 편/오는 편은 편명과 출발 시각", 8, FAINT).pack(anchor="w", pady=px((4, 0)))

    def _offer(self, parent, w, r, d, caption, links_):
        ex = d.get("extra") or {}
        cap = row(parent)
        T(cap, caption, 9, FAINT, True).pack(side="left")
        T(cap, f"   {seller_txt(d.get('source'), d.get('agent'))} 최저  ·  {ago(r['ts'])}", 9, FAINT).pack(side="left")
        line = row(parent, pady=px((4, 0)))
        price_l = T(line, fmt(r["price"]), 20, TEXT, True)
        price_l.pack(side="left")
        self._animate_price(price_l, f"{w['id']}|{r['key']}|offer", r["price"])
        T(line, f"   {date_txt(r['depart'], r['ret'])}", 11, MUTED).pack(side="left", pady=px((6, 0)))
        bag_tag(line, ex, w.get("include_bag")).pack(side="left", padx=px((14, 0)), pady=px((6, 0)))
        if "bag" in ex and ex.get("bag"):
            T(parent, f"운임 {ex['base']:,.0f}원 + 위탁수하물 {ex['bag']:,.0f}원", 9, FAINT).pack(anchor="w")
        self._legs(parent, ex.get("legs"))
        bar = row(parent, pady=px((8, 0)))
        Button(bar, "예약하기", lambda u=r["url"] or links_["스카이스캐너"]: webbrowser.open(u), primary=True).pack(side="left")
        alts = [a for a in d.get("alts") or [] if a.get("price") != r["price"] or a.get("url") != r["url"]]
        if alts:
            k = f"{w['id']}|{r['key']}"
            open_ = k in self.expanded
            Link(bar, f"다른 항공편 {len(alts)}개  {'▴' if open_ else '▾'}", lambda k=k: self._toggle_alts(k),
                 TEXT, ACCENT, 9, True).pack(side="right")
            if open_:
                self._alts(parent, w, alts)

    def _animate_price(self, lbl, key, price, normal=TEXT):
        """Roll the number and tint it green/red when the price changed since it was last shown."""
        prev = self.shown.get(key)
        self.shown[key] = price
        if prev is None or abs(prev - price) < 1:
            return
        anim.count_to(lbl, prev, price, fmt)
        anim.flash(lbl, "fg", GOOD if price < prev else BAD, normal, 1200)

    def _toggle_alts(self, k):
        self.expanded ^= {k}
        self.refresh()

    def _combo(self, parent, w, cal, combo, rt, links_):
        """Two one-way tickets. With Naver on, the same conditions as the round trip are applied
        (time windows, nonstop, bags); otherwise the calendar's cheapest one-ways are shown."""
        if combo:
            d = self._detail(combo)
            o_, b_ = d.get("out") or {}, d.get("back") or {}
            oe, be = o_.get("extra") or {}, b_.get("extra") or {}
            cap = row(parent)
            T(cap, "편도 2장 조합", 9, FAINT, True).pack(side="left")
            T(cap, f"   네이버 최저  ·  가는 편·오는 편 따로 예약  ·  {ago(combo['ts'])}", 9, FAINT).pack(side="left")
            line = row(parent, pady=px((4, 0)))
            price_l = T(line, fmt(combo["price"]), 20, TEXT, True)
            price_l.pack(side="left")
            self._animate_price(price_l, f"{w['id']}|{combo['key']}|combo", combo["price"])
            T(line, f"   {date_txt(combo['depart'], combo['ret'])}", 11, MUTED).pack(side="left", pady=px((6, 0)))
            bag = {"base": oe.get("base", 0) + be.get("base", 0), "bag": (oe.get("bag") or 0) + (be.get("bag") or 0),
                   "bag_known": oe.get("bag_known", True) and be.get("bag_known", True)} if "bag" in oe else {}
            bag_tag(line, bag, w.get("include_bag")).pack(side="left", padx=px((14, 0)), pady=px((6, 0)))
            if rt:
                diff = rt["price"] - combo["price"]
                if diff > 0:
                    Tag(line, f"왕복보다 {diff:,.0f}원 저렴", GOOD, GOOD_BG).pack(side="left", padx=px((8, 0)), pady=px((6, 0)))
                elif diff < 0:
                    T(line, f"   왕복보다 {-diff:,.0f}원 비쌈", 9, FAINT).pack(side="left", pady=px((6, 0)))
            if bag.get("bag"):
                T(parent, f"운임 {bag['base']:,.0f}원 + 위탁수하물 {bag['bag']:,.0f}원", 9, FAINT).pack(anchor="w")
            legs = (oe.get("legs") or [])[:1] + (be.get("legs") or [])[:1]
            self._legs(parent, legs, [o_.get("price"), b_.get("price")])
            bar = row(parent, pady=px((8, 0)))
            Button(bar, "가는 편 예약", lambda: webbrowser.open(d.get("out_url") or links_["네이버"]), primary=True).pack(side="left")
            Button(bar, "오는 편 예약", lambda: webbrowser.open(d.get("back_url") or links_["네이버"]), primary=True).pack(side="left", padx=px((8, 0)))
            return
        d = self._detail(cal)
        cap = row(parent)
        T(cap, "편도 2장 조합", 9, FAINT, True).pack(side="left")
        T(cap, f"   날짜 캘린더 최저가  ·  {ago(cal['ts'])}", 9, FAINT).pack(side="left")
        line = row(parent, pady=px((4, 0)))
        price_l = T(line, fmt(cal["price"]), 20, TEXT, True)
        price_l.pack(side="left")
        self._animate_price(price_l, f"{w['id']}|{cal['key']}|cal", cal["price"])
        T(line, f"   {date_txt(cal['depart'], cal['ret'])}", 11, MUTED).pack(side="left", pady=px((6, 0)))
        Tag(line, "시간대·수하물 확인 전", WARN, WARN_BG).pack(side="left", padx=px((14, 0)), pady=px((6, 0)))
        g = tk.Frame(parent, bg=CARD)
        g.pack(fill="x", pady=px((8, 0)))
        for i, (lab, date_, price, url) in enumerate((("가는 편", cal["depart"], d.get("out"), d.get("out_url")),
                                                      ("오는 편", cal["ret"], d.get("back"), d.get("back_url")))):
            T(g, lab, 9, FAINT).grid(row=i, column=0, sticky="w", padx=px((0, 14)), pady=px(2))
            T(g, date_txt(date_), 10, MUTED).grid(row=i, column=1, sticky="w", padx=px((0, 18)))
            T(g, fmt(price), 10, TEXT, True).grid(row=i, column=2, sticky="e", padx=px((0, 18)))
            if url:
                Link(g, f"{lab} 예약 ›", lambda u=url: webbrowser.open(u), ACCENT, ACCENT_HI, 9, True).grid(
                    row=i, column=3, sticky="w")
        T(parent, "네이버를 켜 두면 다음 확인부터 시간대·직항·수하물 조건을 적용한 편도 가격으로 바뀌어요.", 9, FAINT).pack(
            anchor="w", pady=px((6, 0)))

    def _card(self, w):
        width = self.list._parent_canvas.winfo_width() - px(24)
        if width < 200:
            width = self.winfo_width() - px(64)
        card = CardCanvas(self, self.list, w, width)
        cv = card.draw()
        cv.pack(fill="x", padx=px(12), pady=px(8))
        self._cards.append(card)

    def _toggle(self, w):
        w["enabled"] = not w["enabled"]
        self.app.s.upsert_watch(w)
        self.refresh()

    def _run(self, w):
        self.app.sched.run_now(w["id"], manual=True)
        self.refresh()
        self.start_busy()

    def _delete(self, w):
        def do():
            self.app.s.delete_watch(w["id"])
            self.refresh()
        ConfirmDialog(self.app, "감시 삭제", f"'{w['name']}' 감시를 삭제할까요?",
                      "가격 기록은 남지만 이 감시는 목록에서 사라져요.", "삭제", do, danger=True)


class SalesPage(ctk.CTkFrame):
    def __init__(self, app):
        super().__init__(app.main, fg_color=BG)
        self.app = app
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.pack(fill="x", padx=28, pady=(26, 6))
        label(head, "특가 공지 페이지", 22, weight="bold").pack(side="left")
        Btn(head, "지금 확인", lambda: (app.sched.run_now(SALES_ID), app.toast_status("특가 페이지 확인 중")),
            "primary").pack(side="right")
        label(self, "항공사·여행사 특가 페이지에 '특가/세일' 같은 새 문구가 올라오면 알려드려요. 첫 확인은 현재 상태만 기록해요.",
              12, MUTED).pack(anchor="w", padx=28)

        add = ctk.CTkFrame(self, fg_color=CARD, corner_radius=12)
        add.pack(fill="x", padx=28, pady=12)
        self.e_name = entry(add, "", 180, "이름 (예: 제주항공 이벤트)")
        self.e_name.pack(side="left", padx=(14, 6), pady=12)
        self.e_url = entry(add, "", 420, "https://...")
        self.e_url.pack(side="left", padx=6)
        Btn(add, "추가", self._add, "primary", width=70).pack(side="left", padx=6)

        kw = ctk.CTkFrame(self, fg_color="transparent")
        kw.pack(fill="x", padx=28)
        label(kw, "키워드", 12, MUTED).pack(side="left")
        self.e_kw = entry(kw, ", ".join(app.s.get("sale_keywords") or []), 360)
        self.e_kw.pack(side="left", padx=8)
        label(kw, "주기", 12, MUTED).pack(side="left", padx=(12, 0))
        self.e_int = entry(kw, app.s.get("sale_interval_hours"), 50)
        self.e_int.pack(side="left", padx=6)
        label(kw, "시간", 12, MUTED).pack(side="left")
        Btn(kw, "저장", self._save_kw, width=60).pack(side="left", padx=10)

        self.list = ctk.CTkScrollableFrame(self, fg_color=BG)
        self.list.pack(fill="both", expand=True, padx=18, pady=10)

    def _add(self):
        url = self.e_url.get().strip()
        if not url.startswith("http"):
            self.app.toast_status("주소는 http로 시작해야 해요", BAD)
            return
        pages = self.app.s.get("sale_pages") or []
        pages.append({"name": self.e_name.get().strip() or url, "url": url, "enabled": True})
        self.app.s.set("sale_pages", pages)
        self.e_name.delete(0, "end")
        self.e_url.delete(0, "end")
        self.refresh()

    def _save_kw(self):
        kws = [k.strip() for k in self.e_kw.get().split(",") if k.strip()]
        self.app.s.set("sale_keywords", kws)
        try:
            self.app.s.set("sale_interval_hours", max(float(self.e_int.get()), 0.5))
        except ValueError:
            pass
        self.app.toast_status("저장했어요")

    def refresh(self):
        for c in self.list.winfo_children():
            c.destroy()
        pages = self.app.s.get("sale_pages") or []
        for i, p in enumerate(pages):
            c = ctk.CTkFrame(self.list, fg_color=CARD, corner_radius=10)
            c.pack(fill="x", padx=10, pady=5)
            sw = ctk.CTkSwitch(c, text="", width=40, progress_color=ACCENT, command=lambda i=i: self._toggle(i))
            if p.get("enabled", True):
                sw.select()
            sw.pack(side="left", padx=(12, 4), pady=12)
            label(c, p["name"], 13, weight="bold").pack(side="left", padx=4)
            label(c, p["url"][:70], 11, MUTED).pack(side="left", padx=8)
            Btn(c, "삭제", lambda i=i: self._del(i), "danger", width=56).pack(side="right", padx=8)
            Btn(c, "열기", lambda u=p["url"]: webbrowser.open(u), width=56).pack(side="right")
        self._explore_section()

    def _explore_section(self):
        """Cheapest destinations from each departure airport (Google Explore), cheapest-vs-usual first."""
        eng = self.app.engine
        origins = self.app.s.get("explore_origins") or ["ICN", "KIX", "NRT"]
        T(self.list, "출발지 특가 탐색 · 어디로든 왕복 최저가 (1인)", 12, TEXT, True, bg=BG).pack(anchor="w", padx=px(14), pady=px((22, 2)))
        T(self.list, "평소 가격은 그 목적지의 최근 기록 중앙값이에요. 3번 이상 기록된 곳부터 비교돼요. 누르면 구글에서 열려요.",
          9, MUTED, bg=BG).pack(anchor="w", padx=px(14), pady=px((0, 6)))
        for org in origins:
            rows = eng.explore_snapshot(org)
            name = eng.EXPLORE_ORIGINS.get(org, org)
            c = RoundCard(self.list)
            c.pack(fill="x", padx=10, pady=4)
            T(c, f"{name} 출발", 11, TEXT, True, bg=CARD).pack(anchor="w", padx=px(14), pady=px((10, 4)))
            if not rows:
                T(c, "아직 탐색 기록이 없어요 (하루 한 번, 출발지를 번갈아 확인해요)", 9, FAINT, bg=CARD).pack(anchor="w", padx=px(14), pady=px((0, 10)))
                continue
            rows.sort(key=lambda r: (-(r["pct"] or -99), r["price"]))
            for r in rows[:8]:
                f = tk.Frame(c, bg=CARD, cursor="hand2")
                f.pack(fill="x", padx=px(14), pady=px(2))
                T(f, f"{r.get('name', '')} ({r.get('country', '')})", 10, TEXT, True, bg=CARD, width=22).pack(side="left")
                T(f, f"{r['price']:,.0f}원", 10, TEXT, True, bg=CARD, width=11).pack(side="left")
                if r["pct"] is not None:
                    col = GOOD if r["pct"] >= 15 else (MUTED if r["pct"] > -10 else BAD)
                    txt = f"평소보다 {r['pct']:.0f}% 쌈" if r["pct"] >= 0 else f"평소보다 {-r['pct']:.0f}% 비쌈"
                else:
                    col, txt = FAINT, "기록 쌓는 중"
                T(f, txt, 9, col, True, bg=CARD, width=16).pack(side="left")
                T(f, f"{date_txt(r.get('dep', ''), r.get('ret', ''))}  ·  "
                     f"{'직항' if not r.get('stops') else str(r['stops']) + '회 경유'} {r.get('airline', '')}", 9, MUTED,
                  bg=CARD).pack(side="left")
                for wdg in (f, *f.winfo_children()):
                    wdg.bind("<Button-1>", lambda _e, u=r.get("link"): u and webbrowser.open(u))
            tk.Frame(c, bg=CARD, height=px(8)).pack()

    def _toggle(self, i):
        pages = self.app.s.get("sale_pages")
        pages[i]["enabled"] = not pages[i].get("enabled", True)
        self.app.s.set("sale_pages", pages)

    def _del(self, i):
        pages = self.app.s.get("sale_pages")
        pages.pop(i)
        self.app.s.set("sale_pages", pages)
        self.refresh()


class AlertsPage(ctk.CTkFrame):
    def __init__(self, app):
        super().__init__(app.main, fg_color=BG)
        self.app = app
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.pack(fill="x", padx=28, pady=(26, 6))
        label(head, "알림 기록", 22, weight="bold").pack(side="left")
        self.tab = Segment(head, ["알림", "작업 로그"], "알림", command=lambda _: self.refresh())
        self.tab.pack(side="right")
        self.list = ctk.CTkScrollableFrame(self, fg_color=BG)
        self.list.pack(fill="both", expand=True, padx=18, pady=10)

    def refresh(self):
        for c in self.list.winfo_children():
            c.destroy()
        names = {w["id"]: w["name"] for w in self.app.s.watches()}
        names[SALES_ID] = "특가 공지"
        names["__feeds__"] = "커뮤니티"
        names["__patrol__"] = "순찰"
        if self.tab.get() == "알림":
            rows = self.app.db.recent_alerts(150)
            if not rows:
                label(self.list, "아직 알림이 없어요.", 13, MUTED).pack(pady=40)
            for a in rows:
                c = RoundCard(self.list, radius=10)
                c.pack(fill="x", padx=10, pady=3)
                fg, bg = TIER_COLOR.get(a["tier"], (MUTED, CARD_HI))
                Tag(c, TIER_NAME.get(a["tier"], a["tier"]), fg, bg).pack(side="left", padx=px((14, 12)), pady=px(12))
                T(c, a["title"] or "", 10, TEXT, True).pack(side="left")
                T(c, "   " + dt.datetime.fromtimestamp(a["ts"]).strftime("%m/%d %H:%M"), 9, FAINT).pack(side="left")
                if a.get("url"):
                    Link(c, "열기 ›", lambda u=a["url"]: webbrowser.open(u), ACCENT, ACCENT_HI, 9, True).pack(side="right", padx=px(16))
        else:
            box = ctk.CTkTextbox(self.list, height=600, fg_color=PANEL, font=font(11), text_color=TEXT)
            box.pack(fill="both", expand=True, padx=10)
            for l in self.app.db.recent_logs(300):
                t = dt.datetime.fromtimestamp(l["ts"]).strftime("%m/%d %H:%M")
                box.insert("end", f"[{t}] {l['level'].upper():5} {names.get(l['watch_id'], '-')}: {l['message']}\n")
            box.configure(state="disabled")


class SettingsPage(ctk.CTkFrame):
    def __init__(self, app):
        super().__init__(app.main, fg_color=BG)
        self.app = app
        s = app.s
        body = ctk.CTkScrollableFrame(self, fg_color=BG)
        body.pack(fill="both", expand=True, padx=18, pady=(20, 0))
        label(body, "설정", 22, weight="bold").pack(anchor="w", padx=10, pady=(6, 10))

        def section(title, desc):
            c = ctk.CTkFrame(body, fg_color=CARD, corner_radius=12)
            c.pack(fill="x", padx=10, pady=8)
            label(c, title, 14, weight="bold").pack(anchor="w", padx=16, pady=(14, 0))
            label(c, desc, 11, MUTED, wraplength=760, justify="left").pack(anchor="w", padx=16, pady=(2, 8))
            return c

        def line(parent, title, widget, *buttons):
            f = ctk.CTkFrame(parent, fg_color="transparent")
            f.pack(fill="x", padx=16, pady=(0, 10))
            label(f, title, 12, MUTED, width=120, anchor="w").pack(side="left")
            widget(f).pack(side="left")
            for b in buttons:
                b(f).pack(side="left", padx=6)

        c = section("스카이스캐너 (Apify)", "apify.com 가입 → Settings → API & Integrations 에서 토큰 복사. "
                    "매달 무료 사용량 $5가 주어지고, 기본 감시 2개는 그 안에서 돌아가도록 맞춰져 있어요.")
        line(c, "API 토큰", lambda f: setattr(self, "e_apify", entry(f, s.get("apify_token"), 420, show="•")) or self.e_apify)
        line(c, "Actor", lambda f: setattr(self, "e_actor", entry(f, s.get("apify_actor"), 300)) or self.e_actor)

        c = section("구글 항공편 (SerpApi)", "serpapi.com 무료 가입 → Dashboard 에서 API Key 복사. 무료 월 250회.")
        line(c, "API 키", lambda f: setattr(self, "e_serp", entry(f, s.get("serpapi_key"), 420, show="•")) or self.e_serp,
             lambda f: Btn(f, "남은 횟수 확인", self._serp_check, width=120))

        c = section("텔레그램 알림", "1) 텔레그램에서 @BotFather → /newbot 으로 봇을 만들고 토큰 복사  "
                    "2) 만든 봇에게 아무 메시지나 보내기  3) 아래 'Chat ID 찾기' 클릭")
        line(c, "봇 토큰", lambda f: setattr(self, "e_tg", entry(f, s.get("telegram_token"), 420, show="•")) or self.e_tg)
        line(c, "Chat ID", lambda f: setattr(self, "e_chat", entry(f, s.get("telegram_chat_id"), 200)) or self.e_chat,
             lambda f: Btn(f, "Chat ID 찾기", self._find_chat, width=110),
             lambda f: Btn(f, "테스트 전송", self._test_tg, width=100))

        c = section("아침 요약 · 문제 알림", "매일 정한 시각에 감시별 현재 최저가, 어제 대비 변화, 가격 그래프, API 사용량을 텔레그램으로 보내요. "
                    "같은 소스가 3번 연속 실패하거나 키·사용량 문제가 생기면 바로 알려드려요. 앱이 꺼져 있으면 요약이 오지 않으니 그것도 신호예요.")
        f = ctk.CTkFrame(c, fg_color="transparent")
        f.pack(fill="x", padx=16, pady=(0, 12))
        self.v_sum = ctk.BooleanVar(value=s.get("summary_enabled", True))
        ctk.CTkCheckBox(f, text="매일 아침 요약 받기", variable=self.v_sum, font=font(12), fg_color=ACCENT,
                        hover_color=ACCENT_HI).pack(side="left")
        self.e_sum_h = entry(f, s.get("summary_hour", 9), 50)
        self.e_sum_h.pack(side="left", padx=(16, 6))
        label(f, "시", 12).pack(side="left")
        Btn(f, "지금 요약 보내기", lambda: (app.sched.run_now("__summary__"), self._msg("요약을 보내는 중이에요")),
            width=130).pack(side="left", padx=12)

        from . import feeds as _feeds
        c = section("에러페어 빠른 감시", "커뮤니티(" + ", ".join(f["name"] for f in (s.get("feeds") or _feeds.DEFAULT_FEEDS))
                    + ")에 감시 중인 노선 글이 올라오면 바로 알려요. 네이버 빠른 순찰은 무료로 날짜를 짧게 다시 확인해서, "
                    "가격이 8% 넘게 떨어졌으면 전체 확인을 바로 시작해요. Apify·구글 사용량은 늘지 않아요.")
        f = ctk.CTkFrame(c, fg_color="transparent")
        f.pack(fill="x", padx=16, pady=(0, 12))
        self.v_feeds = ctk.BooleanVar(value=s.get("feeds_enabled", True))
        self.v_patrol = ctk.BooleanVar(value=s.get("patrol_enabled", True))
        ctk.CTkCheckBox(f, text="커뮤니티 감시 (10분마다)", variable=self.v_feeds, font=font(12), fg_color=ACCENT,
                        hover_color=ACCENT_HI).pack(side="left")
        ctk.CTkCheckBox(f, text="네이버 빠른 순찰 (45분마다)", variable=self.v_patrol, font=font(12), fg_color=ACCENT,
                        hover_color=ACCENT_HI).pack(side="left", padx=(18, 0))

        c = section("출발지 특가 탐색 (어디로든)",
                    "고른 출발지에서 갈 수 있는 약 100곳의 왕복 최저가를 구글로 하루 한 번(출발지를 번갈아) 확인해요. "
                    "어떤 목적지가 평소보다 25% 이상 싸지면 알려요. 기록이 3번 쌓인 목적지부터 판단해요. 구글 검색을 월 30회 정도 써요. "
                    "커뮤니티 감시도 한국·일본 출발 항공권 특가 글을 함께 알려요.")
        f = ctk.CTkFrame(c, fg_color="transparent")
        f.pack(fill="x", padx=16, pady=(0, 12))
        self.v_explore = ctk.BooleanVar(value=s.get("explore_enabled", True))
        ctk.CTkCheckBox(f, text="켜기", variable=self.v_explore, font=font(12), fg_color=ACCENT,
                        hover_color=ACCENT_HI).pack(side="left", padx=(0, 18))
        cur_o = s.get("explore_origins") or ["ICN", "KIX", "NRT"]
        self.v_origins = {}
        for code, name in (("ICN", "서울"), ("KIX", "오사카"), ("NRT", "도쿄"), ("FUK", "후쿠오카")):
            v = ctk.BooleanVar(value=code in cur_o)
            self.v_origins[code] = v
            ctk.CTkCheckBox(f, text=f"{name} 출발", variable=v, font=font(12), fg_color=ACCENT,
                            hover_color=ACCENT_HI).pack(side="left", padx=(0, 12))

        c = section("클라우드 순찰 (PC가 꺼져 있어도)",
                    "GitHub가 30분마다 커뮤니티와 네이버를 확인해서 텔레그램으로 알려요. 무료예요. 처음 한 번만 설정하면 돼요: "
                    "① '설정값 복사' → ② 'GitHub 비밀값 열기'에서 이름 PATROL_CONFIG 로 붙여넣기 → "
                    "③ 같은 곳에 TELEGRAM_TOKEN(봇 토큰), TELEGRAM_CHAT_ID(Chat ID)도 추가. 감시를 바꾸면 ①②를 다시 해 주세요.")
        f = ctk.CTkFrame(c, fg_color="transparent")
        f.pack(fill="x", padx=16, pady=(0, 12))
        Btn(f, "① 설정값 복사", self._copy_patrol, width=130).pack(side="left")
        Btn(f, "② GitHub 비밀값 열기", lambda: webbrowser.open(
            "https://github.com/kammy0328/FAREHUNT/settings/secrets/actions"), width=160).pack(side="left", padx=10)
        Btn(f, "실행 기록 보기", lambda: webbrowser.open(
            "https://github.com/kammy0328/FAREHUNT/actions/workflows/patrol.yml"), width=120).pack(side="left")

        c = section("위탁수하물 요금표", "1인·편도·첫 번째 위탁수하물 사전 구매 요금(원). 0이면 운임에 포함. "
                    "'/ 일본 출발 4000엔'을 붙이면 일본에서 출발하는 편은 그 요금을 오늘 환율로 계산해요. "
                    "항공사 공식 요금표(2026년 9~12월, 일본 노선) 기준이고, 목록에 없는 항공사는 40,000원으로 추정해요.")
        from .baggage import table_to_text
        self.t_bag = ctk.CTkTextbox(c, height=170, fg_color=PANEL, border_color=LINE, border_width=1,
                                    font=font(12), text_color=TEXT)
        self.t_bag.pack(fill="x", padx=16, pady=(0, 14))
        self.t_bag.insert("1.0", table_to_text(s.get("bag_fees") or []))

        c = section("결제 단계 추가 비용", "검색 가격에는 없고 결제할 때 붙는 비용을 적어 두면 최저가 비교에 더해요. 한 줄에 하나씩: "
                    "'판매처 = 금액 예약당' (그 판매처에서 살 때 1인당 한 번), '항공사 = 금액 편도당' (좌석 지정처럼 편마다), "
                    "'이름 = 금액 모든 예약'. 비워 두면 아무것도 더하지 않아요. 예: 트립닷컴 = 10000 예약당")
        from .baggage import fees_to_text
        self.t_fees = ctk.CTkTextbox(c, height=90, fg_color=PANEL, border_color=LINE, border_width=1,
                                     font=font(12), text_color=TEXT)
        self.t_fees.pack(fill="x", padx=16, pady=(0, 14))
        self.t_fees.insert("1.0", fees_to_text(s.get("extra_fees") or []))

        fi = s.get("fuel_info") or {}
        c = section("유류할증료 (한국 출발)", "매달 중순에 다음 달 금액이 공지돼요. 앱이 대한항공 공지를 하루 한 번 확인하고, 오르거나 내리면 "
                    "'이달 안에 사세요 / 다음 달에 사세요'를 카드와 텔레그램에 알려요. 자동 확인이 안 되면 일본 노선 편도 금액을 "
                    "'이번 달, 다음 달' 순서로 직접 적어 주세요 (예: 69500, 76000). 비우면 자동 확인으로 돌아가요.")
        jp = fi.get("japan") or []
        self.e_fuel = entry(c, f"{jp[0]}, {jp[1]}" if fi.get("manual") and len(jp) == 2 else "", 220, "자동 확인 중")
        self.e_fuel.pack(anchor="w", padx=16, pady=(0, 6))
        state = (f"다음 달({fi['month']}) 공지 반영됨: 편도 {jp[0]:,}원 → {jp[1]:,}원" if fi.get("month") and len(jp) == 2
                 else "아직 다음 달 공지를 받지 못했어요")
        label(c, state, 11, FAINT).pack(anchor="w", padx=16, pady=(0, 12))

        c = section("앱", f"버전 {VERSION} · 데이터 위치 {DB_PATH.parent}")
        self.v_toast = ctk.BooleanVar(value=s.get("toast", True))
        self.v_auto = ctk.BooleanVar(value=autostart_enabled())
        self.v_min = ctk.BooleanVar(value=s.get("start_minimized", False))
        self.v_manual = ctk.BooleanVar(value=s.get("notify_manual", True))
        self.v_bar = ctk.BooleanVar(value=s.get("custom_titlebar", True))
        for v, t in ((self.v_toast, "윈도우 알림 띄우기"), (self.v_auto, "윈도우 시작할 때 자동 실행 (트레이로)"),
                     (self.v_min, "실행하면 트레이로 바로 숨기기"),
                     (self.v_manual, "직접 확인(지금 확인·전체 확인)하면 결과를 텔레그램으로도 받기"),
                     (self.v_bar, "앱 디자인 제목 표시줄 (닫기·최대화 버튼 통합)")):
            ctk.CTkCheckBox(c, text=t, variable=v, font=font(12), fg_color=ACCENT,
                            hover_color=ACCENT_HI).pack(anchor="w", padx=16, pady=(0, 10))
        f = ctk.CTkFrame(c, fg_color="transparent")
        f.pack(fill="x", padx=16, pady=(0, 14))
        label(f, "화면 크기", 12, MUTED).pack(side="left")
        cur = f"{round(float(s.get('ui_scale', 1.0)) * 100)}%"
        self.o_scale = ctk.CTkOptionMenu(f, values=["90%", "100%", "110%", "125%", "150%", "175%"], width=100,
                                         fg_color=CARD_HI, button_color=LINE, button_hover_color=ACCENT,
                                         dropdown_fg_color=CARD_HI, font=font(12), dropdown_font=font(12))
        self.o_scale.set(cur if cur in ("90%", "100%", "110%", "125%", "150%", "175%") else "100%")
        self.o_scale.pack(side="left", padx=10)
        label(f, "모니터 배율에 더해 적용돼요. 저장하면 바로 바뀌고, 다시 실행하면 전체에 적용돼요.", 11, FAINT).pack(side="left")

        bar = ctk.CTkFrame(self, fg_color=BG)
        bar.pack(fill="x", padx=28, pady=14)
        self.l_msg = label(bar, "", 12, MUTED)
        self.l_msg.pack(side="left")
        Btn(bar, "저장", self._save, "primary").pack(side="right")

    def _msg(self, t, color=MUTED):
        self.l_msg.configure(text=t, text_color=color)

    def _save(self):
        s = self.app.s
        s.set("apify_token", self.e_apify.get().strip())
        s.set("apify_actor", self.e_actor.get().strip() or "topapi~skyscanner-scraper")
        s.set("serpapi_key", self.e_serp.get().strip())
        s.set("telegram_token", self.e_tg.get().strip())
        s.set("telegram_chat_id", self.e_chat.get().strip())
        s.set("toast", self.v_toast.get())
        s.set("summary_enabled", self.v_sum.get())
        try:
            s.set("summary_hour", min(max(int(self.e_sum_h.get()), 0), 23))
        except ValueError:
            pass
        from .baggage import text_to_table
        try:
            s.set("bag_fees", text_to_table(self.t_bag.get("1.0", "end"), s.get("bag_fees") or []))
        except ValueError as e:
            self._msg(str(e), BAD)
            return
        from .baggage import text_to_fees
        try:
            s.set("extra_fees", text_to_fees(self.t_fees.get("1.0", "end")))
        except ValueError as e:
            self._msg(str(e), BAD)
            return
        ft = self.e_fuel.get().replace("원", "").strip()
        if ft:
            try:
                a, b = (int(x.replace(",", "").strip()) for x in ft.replace("→", ",").split(",")[:2])
            except ValueError:
                self._msg("유류할증료는 '이번 달, 다음 달' 금액 두 개로 적어 주세요 (예: 69500, 76000)", BAD)
                return
            from . import fuel
            nm = fuel.next_month(dt.date.today())
            s.set("fuel_info", {"month": nm.strftime("%Y-%m"), "manual": True, "japan": [a, b], "short": [a, b]})
        elif (s.get("fuel_info") or {}).get("manual"):
            s.set("fuel_info", {})
            s.set("last_fuel", 0)
        s.set("start_minimized", self.v_min.get())
        s.set("notify_manual", self.v_manual.get())
        s.set("feeds_enabled", self.v_feeds.get())
        s.set("explore_enabled", self.v_explore.get())
        s.set("explore_origins", [c_ for c_, v_ in self.v_origins.items() if v_.get()] or ["ICN"])
        s.set("patrol_enabled", self.v_patrol.get())
        if self.v_bar.get() != s.get("custom_titlebar", True):
            s.set("custom_titlebar", self.v_bar.get())
            self._msg("제목 표시줄은 다시 실행하면 바뀌어요", MUTED)
        new_scale = int(self.o_scale.get().rstrip("%")) / 100
        if abs(new_scale - float(s.get("ui_scale", 1.0))) > 0.001:
            s.set("ui_scale", new_scale)
            ctk.set_widget_scaling(new_scale)
            UI["s"] = ctk.ScalingTracker.get_widget_scaling(self.app)
            self.app.pages["감시 목록"].refresh()
        try:
            set_autostart(self.v_auto.get())
        except Exception as e:
            self._msg(f"자동 실행 설정 실패: {e}", BAD)
            return
        self._msg("저장했어요", GOOD)

    def _bg(self, fn, ok, fail="실패"):
        def run():
            try:
                r = fn()
                self.after(0, lambda: self._msg(ok(r), GOOD))
            except Exception as e:
                self.after(0, lambda e=e: self._msg(f"{fail}: {e}", BAD))
        threading.Thread(target=run, daemon=True).start()

    def _copy_patrol(self):
        """Watches as JSON for the PATROL_CONFIG secret: routes, dates and conditions only (no keys)."""
        keep = ("id", "name", "mode", "origin", "destination", "date_pairs", "outbound_hours", "return_hours",
                "include_bag", "nonstop_only", "enabled", "flex_days_ahead", "flex_trip_min", "flex_trip_max")
        cfg = {"watches": [{k: w[k] for k in keep if k in w} for w in self.app.s.watches() if w.get("enabled")]}
        if self.app.s.get("feeds"):
            cfg["feeds"] = self.app.s.get("feeds")
        self.clipboard_clear()
        self.clipboard_append(json.dumps(cfg, ensure_ascii=False))
        self._msg("복사했어요. GitHub 비밀값 PATROL_CONFIG 에 붙여넣어 주세요", GOOD)

    def _serp_check(self):
        key = self.e_serp.get().strip()
        self._bg(lambda: google_src.account_info(key),
                 lambda d: f"이번 달 남은 검색 {d.get('total_searches_left', '?')}회", "SerpApi 확인 실패")

    def _find_chat(self):
        tok = self.e_tg.get().strip()

        def ok(cid):
            if not cid:
                return "봇에게 먼저 아무 메시지나 보낸 뒤 다시 눌러 주세요"
            self.e_chat.delete(0, "end")
            self.e_chat.insert(0, cid)
            return f"Chat ID {cid} 찾았어요. 저장을 눌러 주세요"
        self._bg(lambda: notify.telegram_find_chat_id(tok), ok, "텔레그램 확인 실패")

    def _test_tg(self):
        tok, cid = self.e_tg.get().strip(), self.e_chat.get().strip()
        self._bg(lambda: notify.telegram_send(tok, cid, "✈️ <b>FAREHUNT</b> 연결 완료!\n특가가 뜨면 여기로 알려드릴게요.",
                                              "https://www.google.com/travel/flights", "예약 링크 버튼 예시"),
                 lambda _: "테스트 메시지를 보냈어요", "전송 실패")


# ====================================================================== app
class PriceCalendar(ctk.CTkToplevel):
    """Month grid of the cheapest round trip per departure date, coloured cheap -> expensive,
    with Korean / Japanese holidays. Click a day to open that trip on Skyscanner."""
    TINT = ["#0f3b25", "#24391a", "#3a3514", "#432a12", "#47191b"]
    INK = ["#4ade80", "#a3e635", "#facc15", "#fb923c", "#f87171"]

    @staticmethod
    def source(app, w):
        if w["mode"] == "flex" and w.get("sources", {}).get("skyscanner"):
            return w, True
        from .config import calendar_donor
        d = calendar_donor(w, app.s.watches())
        return (d, d["origin"] == w["origin"]) if d else (None, True)

    @classmethod
    def available(cls, app, w):
        src, _ = cls.source(app, w)
        return bool(src and app.db.calendar(src["id"], "out"))

    def __init__(self, app, w):
        super().__init__(app, fg_color=BG)
        self.attributes("-alpha", 0.0)          # stay invisible until placed and faded in
        from . import detector
        self.app, self.w = app, w
        self.title(f"가격 달력 · {w['name']}")
        self.transient(app)
        src, same = self.source(app, w)
        out = app.db.calendar(src["id"], "out" if same else "back")
        back = app.db.calendar(src["id"], "back" if same else "out")
        if w["mode"] == "flex":
            lo_n, hi_n = int(w["flex_trip_min"]), int(w["flex_trip_max"])
        else:
            ns = [(dt.date.fromisoformat(p[1]) - dt.date.fromisoformat(p[0])).days
                  for p in w.get("date_pairs", []) if len(p) > 1 and p[1]]
            lo_n, hi_n = (max(1, min(ns) - 1), max(ns) + 1) if ns else (3, 5)
        self.grid_ = detector.round_trip_grid(out, back, lo_n, hi_n)
        self.nights = (lo_n, hi_n)
        prices = sorted(v["price"] for v in self.grid_.values())
        self.cuts = [prices[int(len(prices) * q)] for q in (0.2, 0.4, 0.6, 0.8)] if len(prices) >= 5 else []
        self.mine = {p[0] for p in w.get("date_pairs", [])} if w["mode"] == "fixed" else set()
        first = min(self.grid_) if self.grid_ else dt.date.today().isoformat()
        self.month = dt.date.fromisoformat(first).replace(day=1)
        if self.mine:
            self.month = dt.date.fromisoformat(min(self.mine)).replace(day=1)

        top = tk.Frame(self, bg=BG)
        top.pack(fill="x", padx=px(22), pady=px((18, 4)))
        T(top, "가격 달력", 15, TEXT, True, bg=BG).pack(side="left")
        T(top, f"   {city_name(w['origin'])} → {city_name(w['destination'])} · {lo_n}~{hi_n}박 왕복 최저가", 10, MUTED, bg=BG).pack(side="left")
        nav = tk.Frame(top, bg=BG)
        nav.pack(side="right")
        Link(nav, "‹", lambda: self._go(-1), TEXT, ACCENT, 15, True, bg=BG).pack(side="left", padx=px(8))
        Link(nav, "›", lambda: self._go(1), TEXT, ACCENT, 15, True, bg=BG).pack(side="left", padx=px(8))
        self.cv = tk.Canvas(self, bg=BG, highlightthickness=0, bd=0)
        self.cv.pack(padx=px(22), pady=px(6))
        self.info = T(self, "날짜에 마우스를 올리면 자세히, 누르면 스카이스캐너로 열려요", 10, MUTED, bg=BG)
        self.info.pack(anchor="w", padx=px(22))
        leg = tk.Frame(self, bg=BG)
        leg.pack(anchor="w", padx=px(22), pady=px((8, 18)))
        T(leg, "싸다 ", 9, FAINT, bg=BG).pack(side="left")
        for c in self.TINT:
            tk.Frame(leg, bg=c, width=px(22), height=px(10)).pack(side="left", padx=1)
        T(leg, " 비싸다      ", 9, FAINT, bg=BG).pack(side="left")
        T(leg, "●", 9, BAD, bg=BG).pack(side="left")
        T(leg, " 한국 공휴일   ", 9, FAINT, bg=BG).pack(side="left")
        T(leg, "●", 9, "#60a5fa", bg=BG).pack(side="left")
        T(leg, " 일본 공휴일   ·   편도 2장 최저가 합계, 수하물 제외", 9, FAINT, bg=BG).pack(side="left")
        self._draw()
        popup.open_popup(self, app)

    def _go(self, step):
        m = self.month.month - 1 + step
        self.month = dt.date(self.month.year + m // 12, m % 12 + 1, 1)
        self._draw()

    def _level(self, price):
        if not self.cuts:
            return 2
        return sum(price > c for c in self.cuts)

    def _draw(self):
        cv = self.cv
        cv.delete("all")
        cw, chh, gap = px(64), px(56), px(4)
        mw = 7 * (cw + gap)
        for mi in range(2):
            m0 = self.month.month - 1 + mi
            first = dt.date(self.month.year + m0 // 12, m0 % 12 + 1, 1)
            ox = mi * (mw + px(26))
            cv.create_text(ox, 0, text=f"{first.year}년 {first.month}월", font=cfont(12, True), fill=TEXT, anchor="nw")
            for i, wd in enumerate("월화수목금토일"):
                cv.create_text(ox + i * (cw + gap) + cw / 2, px(30), text=wd, font=cfont(9),
                               fill=BAD if i == 6 else ("#60a5fa" if i == 5 else FAINT))
            d = first
            row = 0
            while d.month == first.month:
                col = d.weekday()
                x0, y0 = ox + col * (cw + gap), px(44) + row * (chh + gap)
                self._cell(x0, y0, cw, chh, d)
                if col == 6:
                    row += 1
                d += dt.timedelta(days=1)
        cv.configure(width=2 * mw + px(26), height=px(44) + 6 * (chh + gap))

    def _cell(self, x0, y0, cw, chh, d):
        cv = self.cv
        iso = d.isoformat()
        g = self.grid_.get(iso)
        past = d <= dt.date.today()
        lvl = self._level(g["price"]) if g else None
        fill = self.TINT[lvl] if g else PANEL
        tag = f"d{iso}"
        cv.create_rectangle(x0, y0, x0 + cw, y0 + chh, fill=fill, outline=ACCENT if iso in self.mine else "",
                            width=px(2) if iso in self.mine else 0, tags=(tag,))
        hol = holidays_kr_jp.on(iso)
        dcol = FAINT if past else (BAD if (d.weekday() == 6 or any(c == "KR" for c, _ in hol)) else TEXT)
        cv.create_text(x0 + px(6), y0 + px(4), text=str(d.day), font=cfont(9, True), fill=dcol, anchor="nw", tags=(tag,))
        for i, (c, _) in enumerate(hol[:2]):
            cx = x0 + cw - px(8) - i * px(9)
            cv.create_oval(cx - px(3), y0 + px(7), cx + px(3), y0 + px(13), fill=BAD if c == "KR" else "#60a5fa",
                           outline="", tags=(tag,))
        if g and not past:
            cv.create_text(x0 + cw / 2, y0 + chh - px(8), text=f"{g['price'] / 10000:.1f}만" if i18n.lang() != "ja"
                           else (f"¥{g['price'] * i18n.FX['rate']:,.0f}" if i18n.FX.get("rate") else f"{g['price']/1000:.0f}k"),
                           font=cfont(9, True), fill=self.INK[lvl], anchor="s", tags=(tag,))
        cv.tag_bind(tag, "<Enter>", lambda _e: self._hover(iso, g, hol))
        if g and not past:
            cv.tag_bind(tag, "<Button-1>", lambda _e: webbrowser.open(
                links.skyscanner(self.w["origin"], self.w["destination"], iso, g["ret"], self.w["adults"])))
            cv.tag_bind(tag, "<Enter>", lambda _e: (self._hover(iso, g, hol), cv.configure(cursor="hand2")), add="+")
            cv.tag_bind(tag, "<Leave>", lambda _e: cv.configure(cursor=""))

    def _hover(self, iso, g, hol):
        parts = [date_txt(iso)]
        if g:
            parts.append(f"{g['nights']}박 ({date_txt(g['ret'])} 귀국) · {g['price']:,.0f}원")
        else:
            parts.append("가격 정보 없음")
        if hol:
            parts.append(" · ".join(("한국 " if c == "KR" else "일본 ") + n for c, n in hol))
        self.info.configure(text="   ".join(parts))


class StatusPage(ctk.CTkFrame):
    """One place to see whether everything works: app version / update, each source's success rate,
    API usage, and when each watch was / will be checked."""
    SOURCES = [("google", "구글 항공편"), ("skyscanner", "스카이스캐너"), ("naver", "네이버 항공권"), ("sales", "특가 공지 페이지"),
               ("feeds", "커뮤니티"), ("telegram", "텔레그램 전송")]

    def __init__(self, app):
        super().__init__(app.main, fg_color=BG)
        self.app = app
        self._usage = {"ts": 0, "serp": None, "apify": None}
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.pack(fill="x", padx=28, pady=(26, 6))
        label(head, "상태", 22, weight="bold").pack(side="left")
        Btn(head, "새로 고침", lambda: self.refresh(force=True), width=110).pack(side="right")
        self.body = SmoothScrollFrame(self, fg_color=BG)
        self.body.pack(fill="both", expand=True, padx=18, pady=10)

    def _section(self, title):
        T(self.body, title, 11, MUTED, True, bg=BG).pack(anchor="w", padx=px(12), pady=px((16, 6)))
        c = RoundCard(self.body)
        c.pack(fill="x", padx=10)
        return c

    def refresh(self, force=False):
        for c in self.body.winfo_children():
            c.destroy()
        app = self.app
        # ---- app / update
        box = self._section("앱")
        r = tk.Frame(box, bg=CARD)
        r.pack(fill="x", padx=px(16), pady=px(12))
        info = app.update_info
        T(r, f"버전 {VERSION}", 11, TEXT, True, bg=CARD).pack(side="left")
        if info and updater.is_newer(info, VERSION):
            T(r, f"   새 버전 {info['version']} 이 나왔어요", 10, GOOD, True, bg=CARD).pack(side="left")
            busy = getattr(app, "_updating", False)
            b_ = Btn(r, "받는 중..." if busy else "지금 업데이트", app.start_update, kind="primary", width=130)
            if busy:
                b_.configure(state="disabled")
            b_.pack(side="right")
        else:
            T(r, "   최신 버전이에요" if info else "   업데이트 확인 중", 10, FAINT, bg=CARD).pack(side="left")
            Btn(r, "업데이트 확인", app.check_update, width=120).pack(side="right")
        T(box, f"기록 파일 {app.db.size_mb():.1f}MB · 90일 넘은 기록은 하루 최저가만 남기고 매일 정리해요", 9, FAINT,
          bg=CARD).pack(anchor="w", padx=px(16), pady=px((0, 10)))
        self.l_upd = T(box, app.update_msg or "", 9, MUTED, bg=CARD)
        if app.update_msg:
            self.l_upd.pack(anchor="w", padx=px(16), pady=px((0, 10)))

        # ---- sources
        box = self._section("조회 사이트 · 최근 7일")
        st = app.db.source_stats(7)
        for key, name in self.SOURCES:
            d = st.get(key)
            r = tk.Frame(box, bg=CARD)
            r.pack(fill="x", padx=px(16), pady=px(8))
            T(r, name, 10, TEXT, True, bg=CARD, width=14).pack(side="left")
            if not d:
                T(r, "기록 없음", 10, FAINT, bg=CARD).pack(side="left")
                continue
            n = d["ok"] + d["fail"]
            rate = d["ok"] / n * 100 if n else 0
            col = GOOD if rate >= 90 else (WARN if rate >= 60 else BAD)
            T(r, f"{rate:.0f}%", 10, col, True, bg=CARD, width=6).pack(side="left")
            T(r, f"({d['ok']}/{n})", 9, FAINT, bg=CARD, width=10).pack(side="left")
            T(r, f"마지막 성공 {ago(d['last_ok'])}" if d["last_ok"] else "성공 기록 없음", 9, MUTED, bg=CARD).pack(side="left")
            if d["last_err"] and (not d["last_ok"] or d["last_err_ts"] > d["last_ok"] - 86400):
                e = tk.Frame(box, bg=CARD)
                e.pack(fill="x", padx=px(16), pady=px((0, 8)))
                T(e, f"최근 오류 {ago(d['last_err_ts'])} · {d['last_err'][:140]}", 9, WARN if rate >= 60 else BAD,
                  bg=CARD, wraplength=px(720)).pack(anchor="w", padx=px((10, 0)))

        paused = {u: p_ for u, p_ in (app.s.get("feed_paused") or {}).items() if p_.get("until", 0) > time.time()}
        if paused:
            T(box, "쉬는 중: " + ", ".join(p_["name"] for p_ in paused.values())
                   + " · 자동 접속을 허용하지 않는 사이트라 7일마다 한 번만 다시 확인해요 (오류 아님)",
              9, FAINT, bg=CARD, wraplength=px(720)).pack(anchor="w", padx=px(16), pady=px((0, 10)))

        # ---- usage
        box = self._section("API 사용량")
        self.l_use = T(box, "확인 중...", 10, MUTED, bg=CARD)
        self.l_use.pack(anchor="w", padx=px(16), pady=px(12))
        self._load_usage(force)

        # ---- watches
        box = self._section("판정 성적표 · 최근 90일")
        from . import detector
        sc = detector.scorecard(app.db.verdict_rows(90))
        any_ = False
        for kind, title, rule in (("buy", "사라는 판정", "지금 사세요·싸요 판정 뒤 7일 안에 3% 넘게 더 싸지지 않았으면 적중"),
                                  ("wait", "기다리라는 판정", "비싸요·조금 비싸요 판정 뒤 7일 안에 3% 넘게 내려갔으면 적중")):
            hit, n = sc[kind]
            r = tk.Frame(box, bg=CARD)
            r.pack(fill="x", padx=px(16), pady=px((10, 0)))
            T(r, title, 10, TEXT, True, bg=CARD, width=14).pack(side="left")
            if n:
                any_ = True
                pct = hit / n * 100
                col = GOOD if pct >= 70 else (WARN if pct >= 50 else BAD)
                T(r, f"{pct:.0f}%", 10, col, True, bg=CARD, width=6).pack(side="left")
                T(r, f"{n}번 중 {hit}번 적중", 9, MUTED, bg=CARD).pack(side="left")
            else:
                T(r, "아직 채점할 판정이 없어요", 9, FAINT, bg=CARD).pack(side="left")
            T(box, rule, 8, FAINT, bg=CARD).pack(anchor="w", padx=px(16), pady=px((2, 0)))
        T(box, (f"채점 대기 {sc['pending']}건 · " if sc["pending"] else "") +
          "판정 뒤 7일이 지나야 채점돼요" + ("" if any_ else ". 기록이 쌓이면 판정을 얼마나 믿어도 되는지 보여줘요"),
          9, MUTED, bg=CARD).pack(anchor="w", padx=px(16), pady=px((10, 12)))

        box = self._section("확인 타이밍 학습")
        from . import detector, sale_seasons
        info = app.engine.drop_info()
        txt = detector.hot_hours_text(info)
        T(box, (f"가격이 주로 내려간 시간: {txt}  (하락 {info['events']}번 기준) · 이 시간대엔 네이버 순찰을 15분마다 해요"
                if txt else f"하락이 8번 쌓이면 가격이 주로 내려가는 시간을 알려줘요 (지금 {info['events']}번) · "
                            "그 시간대엔 네이버 순찰을 15분마다 해요"),
          10, TEXT if txt else MUTED, bg=CARD, wraplength=px(720)).pack(anchor="w", padx=px(16), pady=px((12, 8)))
        learned = app.db.sale_events()
        mine = set()
        for w in app.s.watches():
            mine |= app.engine.route_airlines(w)
        for al in sale_seasons.known_airlines(learned):
            st = sale_seasons.status(al, learned.get(al, []))
            if not st:
                continue
            r = tk.Frame(box, bg=CARD)
            r.pack(fill="x", padx=px(16), pady=px(3))
            T(r, f"{al} {st['label']}", 10, TEXT, True, bg=CARD, width=22).pack(side="left")
            when = "진행 중" if st["active"] else ("곧 시작" if st["soon"] else "다음 예상")
            col = GOOD if st["active"] else (WARN if st["soon"] else MUTED)
            T(r, f"{when} {date_txt(st['start'])} ~ {date_txt(st['end'])}", 9, col, True, bg=CARD).pack(side="left")
            n = len(learned.get(al, []))
            T(r, ("   · 감시 노선 항공사" if al in mine else "") + (f"   · 직접 본 세일 {n}번" if n else ""), 9, FAINT,
              bg=CARD).pack(side="left")
        T(box, "세일 시기 1주 전부터 끝날 때까지 그 항공사가 다니는 노선을 더 자주 확인해요. 시기는 지난 세일 기록과 "
               "앱이 특가 공지·커뮤니티에서 본 세일로 매년 갱신돼요.", 9, FAINT, bg=CARD,
          wraplength=px(720)).pack(anchor="w", padx=px(16), pady=px((8, 12)))

        box = self._section("감시 일정")
        for w in app.s.watches():
            r = tk.Frame(box, bg=CARD)
            r.pack(fill="x", padx=px(16), pady=px(7))
            T(r, w["name"], 10, TEXT if w["enabled"] else FAINT, True, bg=CARD).pack(side="left")
            last = app.db.last_run(w["id"])
            if not w["enabled"]:
                t = "꺼져 있음"
            else:
                iv = app.engine.effective_interval(w)
                nxt = (last or 0) + iv * 3600 - time.time()
                t = (f"마지막 확인 {ago(last)}" if last else "아직 확인 전") + \
                    (f"  ·  다음 확인 약 {max(nxt, 0) / 3600:.1f}시간 후" if last else "")
            T(r, t, 9, MUTED, bg=CARD).pack(side="right")

    def _load_usage(self, force):
        u = self._usage
        if not force and time.time() - u["ts"] < 600 and u["ts"]:
            self._show_usage()
            return

        def work():
            try:
                u["serp"] = self.app.engine.src.serp_left()
            except Exception as e:  # noqa: BLE001
                u["serp"] = f"확인 실패: {e}"
            try:
                u["apify"] = self.app.engine.src.apify_usage()
            except Exception as e:  # noqa: BLE001
                u["apify"] = f"확인 실패: {e}"
            u["ts"] = time.time()
            try:
                self.after(0, self._show_usage)
            except Exception:  # noqa: BLE001
                pass
        threading.Thread(target=work, daemon=True).start()

    def _show_usage(self):
        u = self._usage
        if not getattr(self, "l_use", None) or not self.l_use.winfo_exists():
            return
        g = u["serp"]
        a = u["apify"]
        gl = f"구글(SerpApi) 이번 달 남은 검색 {g}회 / 250" if isinstance(g, (int, float)) else f"구글(SerpApi) {g or '키 없음'}"
        al = f"Apify 이번 달 사용 ${a:.2f} / $5" if isinstance(a, (int, float)) else f"Apify {a or '토큰 없음'}"
        self.l_use.configure(text=gl + "\n" + al)


class App(ctk.CTk):
    def __init__(self, minimized=False):
        try:   # keep the "start with Windows" entry pointing at this copy (e.g. after moving to the installer)
            if getattr(sys, "frozen", False) and autostart_enabled():
                set_autostart(True)
        except Exception:  # noqa: BLE001
            pass
        ctk.set_appearance_mode("dark")
        boot = Settings()
        try:
            ctk.set_widget_scaling(float(boot.get("ui_scale", 1.0)))
        except Exception:
            pass
        i18n.set_lang(boot.get("lang", "ko"))
        i18n.install()
        set_family()
        super().__init__(fg_color=BG)
        self.title(f"{APP_NAME}  ·  항공권 특가 감시")
        self.geometry("1080x720")
        self.minsize(900, 600)
        try:
            self.iconbitmap(resource("assets/icon.ico"))
        except Exception:
            pass

        try:
            backup_before_upgrade()
        except Exception:
            pass
        self.s = Settings()
        self.db = DB(DB_PATH)
        self.events: queue.Queue = queue.Queue()
        self.engine = Engine(self.s, self.db, on_event=lambda k, d: self.events.put((k, d)),
                             icon_path=resource("assets/icon.png"))
        self.sched = Scheduler(self.s, self.db, self.engine)
        try:
            self.engine.clean_feed_alerts()
        except Exception:  # noqa: BLE001
            pass
        UI["s"] = ctk.ScalingTracker.get_widget_scaling(self)

        self.update_info = None
        self.update_msg = ""
        self.progress_log: list[dict] = []          # lines of the current / last check batch
        self.progress_frac: dict[str, float] = {}
        self.progress_last: dict[str, str] = {}
        self.frameless = (sys.platform == "win32" or os.environ.get("FAREHUNT_FRAMELESS") == "1") \
            and bool(self.s.get("custom_titlebar", True))
        self.maximized = False
        self._normal_geo = None
        if self.frameless:
            self.overrideredirect(True)
        self.current = None
        self._load_fx()
        self._build_ui()
        self.after(6 * 3600 * 1000, self._fx_tick)
        if self.frameless:
            self.after(0, self._win_frameless_fix)

        anim.fade_in(self, 260)
        self.tray = None
        self.protocol("WM_DELETE_WINDOW", self.hide)
        self._start_tray()
        self.sched.start()
        from .tgcmd import TelegramCommands
        self.tgcmd = TelegramCommands(self.s, self.db, self.sched, self.engine,
                                      on_paused=lambda v: self.events.put(("paused", {"value": v})))
        self.tgcmd.start()
        self.after(500, self._poll)
        self.after(4000, self._update_tick)
        self.after(30000, self._tick)
        if minimized or self.s.get("start_minimized"):
            self.after(200, self.hide)
        else:
            self._intro()

    # ---------------------------------------------------------------- layout
    def _build_ui(self):
        self.top = tk.Frame(self, bg=BG, height=px(38))
        self.top.pack(side="top", fill="x")
        self.top.pack_propagate(False)
        self._build_titlebar(self.top)
        self.body = tk.Frame(self, bg=BG)
        self.body.pack(side="top", fill="both", expand=True)

        side = ctk.CTkFrame(self.body, fg_color=BG, width=200, corner_radius=0)
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        ctk.CTkFrame(self.body, fg_color=LINE, width=1, corner_radius=0).pack(side="left", fill="y")
        logo = tk.Frame(side, bg=BG)
        logo.pack(anchor="w", padx=px(24), pady=px((6, 0)))
        tk.Label(logo, text="FARE", font=F(15, True), fg=TEXT, bg=BG, padx=0).pack(side="left")
        tk.Label(logo, text="HUNT", font=F(15, True), fg=ACCENT, bg=BG, padx=0).pack(side="left")
        tk.Label(side, text="항공권 특가 감시", font=F(9), fg=FAINT, bg=BG).pack(anchor="w", padx=px(24), pady=px((2, 28)))
        self.main = ctk.CTkFrame(self.body, fg_color=BG, corner_radius=0)
        self.main.pack(side="left", fill="both", expand=True)

        # pages are built the first time they are opened: the window appears sooner
        self.pages = _LazyPages(self, {"감시 목록": WatchesPage, "특가 공지": SalesPage, "알림 기록": AlertsPage,
                                       "상태": StatusPage, "설정": SettingsPage})
        self.main.bind("<Configure>", lambda _e: self._place_page(), add="+")
        self.nav = {}
        self.side = side
        for name in self.pages.names:
            r = tk.Frame(side, bg=BG)
            r.pack(fill="x", padx=px(12), pady=px(1))
            tk.Frame(r, bg=BG, width=px(3)).pack(side="left", fill="y")
            b = ctk.CTkButton(r, text=name, anchor="w", height=38, corner_radius=9, font=font(13, "bold"),
                              fg_color="transparent", hover_color=CARD_HI, text_color=FAINT,
                              command=lambda n=name: self.show(n))
            b.pack(side="left", fill="x", expand=True, padx=(6, 0))
            self.nav[name] = (b, r)
        self.nav_bar = tk.Frame(side, bg=ACCENT, width=px(3))       # one marker that slides between items

        bottom = ctk.CTkFrame(side, fg_color="transparent")
        bottom.pack(side="bottom", fill="x", padx=16, pady=16)
        self.l_status = label(bottom, "●  일시정지" if self.sched.paused else "●  감시 중", 12,
                              WARN if self.sched.paused else GOOD)
        self.l_status.pack(anchor="w")
        self.b_pause = Btn(bottom, "다시 시작" if self.sched.paused else "일시정지", self._pause, width=170)
        self.b_pause.pack(anchor="w", pady=(8, 0))
        self.l_toast = label(bottom, "", 11, MUTED, wraplength=170, justify="left")
        self.l_toast.pack(anchor="w", pady=(8, 0))
        if self.frameless:
            self._build_grips()
        cur = self.current
        self.current = None
        self.show(cur or ("감시 목록" if (self.s.get("apify_token") or self.s.get("serpapi_key")) else "설정"))

    # ---------------------------------------------------------------- title bar
    def _build_titlebar(self, bar):
        """App-styled title bar: drag to move, double-click to maximize, KR/JP, minimize / maximize / close."""
        right = tk.Frame(bar, bg=BG)
        right.pack(side="right", fill="y")
        if self.frameless:
            self._winbtn(right, "close", self.hide, "#e5484d", "닫기 (트레이로)").pack(side="right", fill="y")
            self._winbtn(right, "max", self.toggle_max, CARD_HI, "최대화").pack(side="right", fill="y")
            self._winbtn(right, "min", self.minimize, CARD_HI, "최소화").pack(side="right", fill="y")
        self._lang_toggle(right).pack(side="right", padx=px((0, 14)), pady=px(7))
        left = tk.Frame(bar, bg=BG)
        left.pack(side="left", fill="both", expand=True)
        self._title_left = left
        tk.Label(left, text=f"FAREHUNT  {VERSION}", font=F(8, True), fg=FAINT, bg=BG).pack(side="left", padx=px(16))
        for wdg in (bar, left) + tuple(left.winfo_children()):
            wdg.bind("<ButtonPress-1>", self._drag_start)
            wdg.bind("<B1-Motion>", self._drag_move)
            wdg.bind("<Double-Button-1>", lambda _e: self.toggle_max())

    # ---------------------------------------------------------------- in-app update
    def check_update(self, quiet=False):
        def work():
            try:
                info = updater.latest()
            except Exception as e:  # noqa: BLE001
                info = None
                if not quiet:
                    self.update_msg = f"업데이트 확인 실패: {e}"
            self.update_info = info or self.update_info
            self.events.put(("update", {}))
        if not quiet:
            self.update_msg = "확인 중..."
        threading.Thread(target=work, daemon=True).start()

    def _update_tick(self):
        self.check_update(quiet=True)
        self.after(6 * 3600 * 1000, self._update_tick)

    def _show_update_pill(self):
        info = self.update_info
        if getattr(self, "_upd_pill", None) and self._upd_pill.winfo_exists():
            self._upd_pill.destroy()
        if not (info and updater.is_newer(info, VERSION)):
            return
        self._upd_pill = tk.Label(self._title_left, text=f"새 버전 {info['version']} 업데이트 ›", font=F(8, True),
                                  fg="#ffffff", bg="#16a34a", padx=px(10), pady=px(2), cursor="hand2")
        self._upd_pill.pack(side="left", pady=px(8))
        self._upd_pill.bind("<Button-1>", lambda _e: self.show("상태"))

    def start_update(self):
        info = self.update_info
        if not info or getattr(self, "_updating", False):
            return
        if not updater.can_self_update():
            webbrowser.open(info["page"])
            return
        self._updating = True
        self.update_msg = "새 버전을 받는 중... 0%"
        self.refresh_all()

        def prog(p):
            self.update_msg = f"새 버전을 받는 중... {p * 100:.0f}%"
            self.events.put(("update_progress", {}))

        def work():
            try:
                path = updater.download(info, prog)
            except Exception as e:  # noqa: BLE001
                self._updating = False
                self.update_msg = f"다운로드 실패: {e}"
                self.events.put(("update", {}))
                return
            self.update_msg = "설치하고 다시 시작해요..."
            self.events.put(("update_ready", {"path": path}))
        threading.Thread(target=work, daemon=True).start()

    def _fx_tick(self):
        self._load_fx()
        self.after(6 * 3600 * 1000, self._fx_tick)

    def _lang_toggle(self, parent):
        """KR / JP pill. Switching re-translates the window in place (no rebuild), so it is instant."""
        f = tk.Frame(parent, bg=LINE, padx=1, pady=1)
        inner = tk.Frame(f, bg=PANEL)
        inner.pack(fill="both", expand=True)
        self._pill = {}
        for code, txt in (("ko", "KR"), ("ja", "JP")):
            b = tk.Label(inner, text=txt, font=F(8, True), padx=px(9), pady=0, cursor="hand2", height=1)
            b.pack(side="left", fill="y", padx=1, pady=1)
            b.bind("<Button-1>", lambda _e, c=code: self.switch_lang(c))
            b.bind("<Enter>", lambda _e, c=code: self._pill_hover(c, True))
            b.bind("<Leave>", lambda _e, c=code: self._pill_hover(c, False))
            self._pill[code] = b
        self._paint_pill()
        return f

    def _paint_pill(self):
        for code, b in self._pill.items():
            on = i18n.lang() == code
            b.configure(fg="#ffffff" if on else FAINT, bg=ACCENT if on else PANEL)

    def _pill_hover(self, code, inside):
        if i18n.lang() != code:
            self._pill[code].configure(fg=TEXT if inside else FAINT)

    def _winbtn(self, parent, kind, cmd, hover_bg, tip=""):
        w, h = px(46), px(38)
        cv = tk.Canvas(parent, width=w, height=h, bg=BG, highlightthickness=0, bd=0, cursor="hand2")
        cx, cy, r = w / 2, h / 2, px(5)
        lw = max(1, px(1))
        if kind == "close":
            items = [cv.create_line(cx - r, cy - r, cx + r + 1, cy + r + 1, fill=MUTED, width=lw),
                     cv.create_line(cx - r, cy + r, cx + r + 1, cy - r - 1, fill=MUTED, width=lw)]
        elif kind == "min":
            items = [cv.create_line(cx - r, cy, cx + r + 1, cy, fill=MUTED, width=lw)]
        else:
            items = [cv.create_rectangle(cx - r, cy - r, cx + r, cy + r, outline=MUTED, width=lw)]
            self._max_cv = (cv, items[0], cx, cy, r, lw)
        cv._kind = kind

        def enter(_e):
            anim.tween_color(cv, "bg", hover_bg, 120)
            for it in items:
                cv.itemconfigure(it, **({"fill": "#ffffff"} if cv.type(it) == "line" else {"outline": TEXT}))

        def leave(_e):
            anim.tween_color(cv, "bg", BG, 160)
            for it in items:
                cv.itemconfigure(it, **({"fill": MUTED} if cv.type(it) == "line" else {"outline": MUTED}))
        cv.bind("<Enter>", enter)
        cv.bind("<Leave>", leave)
        cv.bind("<ButtonRelease-1>", lambda e: cmd() if 0 <= e.x < w and 0 <= e.y < h else None)
        return cv

    def _update_max_icon(self):
        if not getattr(self, "_max_cv", None):
            return
        cv, it, cx, cy, r, lw = self._max_cv
        for extra in cv.find_withtag("restore2"):
            cv.delete(extra)
        if self.maximized:   # two overlapping squares = restore
            cv.coords(it, cx - r, cy - r + px(2), cx + r - px(2), cy + r)
            cv.create_line(cx - r + px(2), cy - r, cx + r, cy - r, cx + r, cy + r - px(2), fill=MUTED, width=lw,
                           tags=("restore2",))
        else:
            cv.coords(it, cx - r, cy - r, cx + r, cy + r)

    def _build_grips(self):
        g = px(5)
        specs = (("e", dict(relx=1, x=-g, y=0, width=g, relheight=1), "sb_h_double_arrow"),
                 ("w", dict(x=0, y=0, width=g, relheight=1), "sb_h_double_arrow"),
                 ("s", dict(x=0, rely=1, y=-g, relwidth=1, height=g), "sb_v_double_arrow"),
                 ("se", dict(relx=1, rely=1, x=-px(12), y=-px(12), width=px(12), height=px(12)), "size_nw_se" if sys.platform == "win32" else "bottom_right_corner"))
        self._grips = []
        for edge, place, cur in specs:
            f = tk.Frame(self, bg=BG, cursor=cur)
            f.place(**place)
            f.bind("<ButtonPress-1>", lambda e, ed=edge: self._resize_start(e, ed))
            f.bind("<B1-Motion>", self._resize_move)
            f.bind("<ButtonRelease-1>", self._resize_end)
            self._grips.append(f)

    def _raise_grips(self):
        for f in getattr(self, "_grips", []):
            f.tk.call("raise", f._w)

    # window moves/resizes work in real screen pixels, so CTk's own geometry scaling is bypassed
    def _geo(self, s):
        tk.Wm.wm_geometry(self, s)

    def _drag_start(self, e):
        self._drag = (e.x_root, e.y_root, self.winfo_x(), self.winfo_y())

    def _drag_move(self, e):
        if not getattr(self, "_drag", None):
            return
        x0, y0, wx, wy = self._drag
        if self.maximized:
            if abs(e.x_root - x0) + abs(e.y_root - y0) < px(6):
                return
            rel = (e.x_root - self.winfo_x()) / max(self.winfo_width(), 1)
            self.toggle_max()
            self.update_idletasks()
            wx, wy = int(e.x_root - self.winfo_width() * rel), e.y_root - px(14)
            self._drag = (e.x_root, e.y_root, wx, wy)
            x0, y0 = e.x_root, e.y_root
        self._geo(f"+{wx + e.x_root - x0}+{wy + e.y_root - y0}")

    def _resize_end(self, _e=None):
        self.resizing = False

    def _resize_start(self, e, edge):
        self.resizing = True
        self._rs_pending = None
        self._rs = (edge, e.x_root, e.y_root, self.winfo_x(), self.winfo_y(), self.winfo_width(), self.winfo_height())

    def _resize_move(self, e):
        # apply at most once per frame: Windows sends far more motion events than can be laid out
        first = getattr(self, "_rs_pending", None) is None
        self._rs_pending = (e.x_root, e.y_root)
        if first:
            self.after(16, self._resize_apply)

    def _resize_apply(self):
        pend, self._rs_pending = self._rs_pending, None
        if not pend:
            return

        class _E:
            x_root, y_root = pend
        self._resize_now(_E)

    def _resize_now(self, e):
        edge, x0, y0, wx, wy, ww, wh = self._rs
        dx, dy = e.x_root - x0, e.y_root - y0
        mw, mh = px(900), px(600)
        x, w, h = wx, ww, wh
        if "e" in edge:
            w = max(mw, ww + dx)
        if edge == "w":
            w = max(mw, ww - dx)
            x = wx + ww - w
        if "s" in edge:
            h = max(mh, wh + dy)
        self.maximized = False
        self._geo(f"{w}x{h}+{x}+{wy}")

    def _work_area(self):
        """Usable area (without the taskbar) of the monitor the window is on."""
        if sys.platform == "win32":
            try:
                import ctypes
                from ctypes import wintypes

                class MONITORINFO(ctypes.Structure):
                    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                                ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]
                hwnd = ctypes.windll.user32.GetParent(self.winfo_id())
                mon = ctypes.windll.user32.MonitorFromWindow(hwnd, 2)
                mi = MONITORINFO()
                mi.cbSize = ctypes.sizeof(MONITORINFO)
                ctypes.windll.user32.GetMonitorInfoW(mon, ctypes.byref(mi))
                r = mi.rcWork
                return r.left, r.top, r.right - r.left, r.bottom - r.top
            except Exception:  # noqa: BLE001
                pass
        return 0, 0, self.winfo_screenwidth(), self.winfo_screenheight()

    def toggle_max(self):
        if not self.frameless:
            self.state("normal" if self.state() == "zoomed" else "zoomed")
            return
        if self.maximized:
            self._geo(self._normal_geo or "1080x720+100+80")
            self.maximized = False
        else:
            self._normal_geo = f"{self.winfo_width()}x{self.winfo_height()}+{self.winfo_x()}+{self.winfo_y()}"
            x, y, w, h = self._work_area()
            self._geo(f"{w}x{h}+{x}+{y}")
            self.maximized = True
        self._update_max_icon()

    def minimize(self):
        if sys.platform == "win32":
            try:
                import ctypes
                ctypes.windll.user32.ShowWindow(ctypes.windll.user32.GetParent(self.winfo_id()), 6)
                return
            except Exception:  # noqa: BLE001
                pass
        self.iconify()

    def _win_frameless_fix(self):
        """A borderless Tk window has no taskbar button by default; give it one (and Win11 round corners)."""
        try:
            import ctypes
            u = ctypes.windll.user32
            hwnd = u.GetParent(self.winfo_id())
            ex = u.GetWindowLongW(hwnd, -20)
            u.SetWindowLongW(hwnd, -20, (ex & ~0x80) | 0x40000)          # -TOOLWINDOW +APPWINDOW
            st = u.GetWindowLongW(hwnd, -16)
            u.SetWindowLongW(hwnd, -16, st | 0x20000 | 0x80000)          # MINIMIZEBOX | SYSMENU
            try:
                pref = ctypes.c_int(2)
                ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(pref), ctypes.sizeof(pref))
            except Exception:  # noqa: BLE001
                pass
            self.withdraw()
            self.after(10, self.deiconify)
        except Exception:  # noqa: BLE001
            pass

    # ---------------------------------------------------------------- yen (Japanese screen)
    def _load_fx(self, fetch=True):
        rate, _ = fx.cached(self.s)
        i18n.FX["rate"] = float(rate) if (rate and i18n.lang() == "ja") else None
        if fetch and i18n.lang() == "ja":
            fx.refresh_async(self.s, lambda r, t: self.events.put(("fx", {})))

    def fx_text(self) -> str:
        if i18n.lang() != "ja":
            return ""
        rate, ts = fx.cached(self.s)
        if not rate:
            return "  ·  為替レート取得中"
        when = dt.datetime.fromtimestamp(float(ts or time.time())).strftime("%m/%d %H:%M")
        return f"  ·  ¥1 = {1 / float(rate):,.2f}ウォン ({when} 更新)"

    # ---------------------------------------------------------------- language
    def switch_lang(self, lang):
        """Instant: swap the language, re-translate the existing widgets, redraw only the visible page."""
        if lang == i18n.lang():
            return
        self.s.set("lang", lang)
        old = FAM
        i18n.set_lang(lang)
        set_family()
        self._load_fx()
        _CTK_FONTS[:] = [r for r in _CTK_FONTS if r() is not None]
        for r in ([] if fonts.STATE["ok"] else _CTK_FONTS):     # the bundled font covers both languages
            try:
                r().configure(family=FAM)
            except Exception:  # noqa: BLE001
                pass
        i18n.retranslate(self, FAM, set() if fonts.STATE["ok"] else UI_FAMILIES - {FAM} | {old})
        self._paint_pill()
        p = self.pages.get(self.current)
        if p is not None and hasattr(p, "refresh"):
            p.refresh()

    # ---------------------------------------------------------------- intro
    def _intro(self, total_ms=1050):
        """Logo fades in, a flight path draws itself with a small plane, then everything fades away.
        Positions follow the live canvas size, so it stays centered while the window is still being laid out."""
        cv = tk.Canvas(self, bg=BG, highlightthickness=0, bd=0)
        cv.place(x=0, y=0, relwidth=1, relheight=1)
        cv.tk.call("raise", cv._w)  # Canvas.lift() means raising a canvas item, so use Tk's raise
        fare = cv.create_text(0, 0, text="FARE", font=F(30, True), fill=BG, anchor="e")
        hunt = cv.create_text(0, 0, text="HUNT", font=F(30, True), fill=BG, anchor="w")
        sub = cv.create_text(0, 0, text="항공권 특가 감시", font=F(10), fill=BG)
        half = px(130)
        track = cv.create_line(0, 0, 1, 0, fill=BG, width=max(1, px(1)))
        path = cv.create_line(0, 0, 1, 0, fill=ACCENT, width=max(2, px(2)), capstyle="round")
        sz = px(7)
        plane = cv.create_polygon(0, 0, 0, 0, 0, 0, fill=BG, outline="")
        steps = total_ms // anim.FRAME_MS
        # FARE/HUNT are anchored at the middle; shift so the whole word is centred despite unequal widths
        fw, hw = cfont(30, True).measure("FARE"), cfont(30, True).measure("HUNT")
        shift = (fw - hw) / 2

        def frame(i=0):
            if not cv.winfo_exists():
                return
            W, H = cv.winfo_width(), cv.winfo_height()
            if W < 50 or H < 50:
                W, H = self.winfo_width(), self.winfo_height()
            cx, cy = W / 2, H / 2 - px(34)
            ly = cy + px(68)
            cv.coords(fare, cx + shift, cy)
            cv.coords(hunt, cx + shift, cy)
            cv.coords(sub, cx, cy + px(38))
            cv.coords(track, cx - half, ly, cx + half, ly)
            t = i * anim.FRAME_MS
            a_in = anim.ease_out(min(t / 350, 1))
            a_out = 1 - anim.ease_out(min(max(t - (total_ms - 380), 0) / 380, 1))
            k = a_in * a_out
            cv.itemconfigure(fare, fill=anim.mix(BG, TEXT, k))
            cv.itemconfigure(hunt, fill=anim.mix(BG, ACCENT, k))
            cv.itemconfigure(sub, fill=anim.mix(BG, FAINT, k))
            cv.itemconfigure(track, fill=anim.mix(BG, LINE, k))
            g = anim.ease_out(min(max(t - 140, 0) / 520, 1))      # flight path draws in
            hx = cx - half + 2 * half * g
            hy = ly - px(10) * 4 * g * (1 - g)                      # gentle arc
            cv.coords(path, cx - half, ly, hx, ly)
            cv.coords(plane, hx + sz, hy, hx - sz, hy - sz * 0.6, hx - sz * 0.4, hy, hx - sz, hy + sz * 0.6)
            cv.itemconfigure(path, fill=anim.mix(BG, ACCENT, k))
            cv.itemconfigure(plane, fill=anim.mix(BG, ACCENT if g < 1 else TEXT, k))
            if i < steps:
                cv.after(anim.FRAME_MS, frame, i + 1)
            else:
                cv.destroy()
        self.after(30, frame)

    # ---------------------------------------------------------------- nav / status
    MAX_CONTENT = 1380          # wider windows keep the content centred instead of stretching it

    def _place_page(self, dy=0):
        p = self.pages.built.get(self.current)
        if p is None:
            return
        w = self.main.winfo_width()
        cw = min(w, px(self.MAX_CONTENT)) if w > 1 else 0
        if cw:        # raw Tk place: real pixels (CTk's own place() rescales and refuses a width)
            tk.Place.place_configure(p, x=(w - cw) // 2, y=dy, width=cw, relwidth="", relheight=1)
        else:
            tk.Place.place_configure(p, x=0, y=dy, relwidth=1, relheight=1)

    def _move_nav_bar(self, name, animate=True):
        row = self.nav[name][1]
        self.update_idletasks()
        y1, h = row.winfo_y() + px(7), max(row.winfo_height() - px(14), px(12))
        x = row.winfo_x()
        try:
            y0 = int(self.nav_bar.place_info().get("y", y1))
        except (ValueError, tk.TclError):
            y0 = y1
        if not animate or not self.nav_bar.winfo_ismapped() or y0 == y1:
            self.nav_bar.place(x=x, y=y1, height=h)
            return
        steps = max(1, 200 // anim.FRAME_MS)

        def step(i=1):
            k = anim.ease_out(i / steps)
            stretch = round(abs(y1 - y0) * 0.35 * (1 - abs(2 * k - 1)))      # stretches while it travels
            self.nav_bar.place(x=x, y=round(y0 + (y1 - y0) * k) - (stretch if y1 < y0 else 0), height=h + stretch)
            if i < steps:
                self._nav_job = self.after(anim.FRAME_MS, step, i + 1)
        if getattr(self, "_nav_job", None):
            self.after_cancel(self._nav_job)
        step()

    def show(self, name):
        prev = self.current
        if prev and prev in self.pages.built:
            self.pages.built[prev].place_forget()
        self.current = name
        for n, (b, _row) in self.nav.items():
            on = n == name
            b.configure(fg_color=CARD_HI if on else "transparent", text_color=TEXT if on else FAINT)
        self.after(1, lambda: self._move_nav_bar(name, animate=bool(prev)))
        p = self.pages[name]
        if hasattr(p, "refresh"):
            p.refresh()
        if not prev or prev == name:
            self._place_page()
        else:                                     # new page settles in from slightly below
            steps = max(1, 150 // anim.FRAME_MS)
            off = px(14)

            def step(i=0):
                if self.current != name:
                    return
                self._place_page(round(off * (1 - anim.ease_out(i / steps))))
                if i < steps:
                    self.after(anim.FRAME_MS, step, i + 1)
            step()
        self._raise_grips()

    def refresh_all(self):
        p = self.pages[self.current]
        if hasattr(p, "refresh"):
            p.refresh()

    def toast_status(self, text, color=MUTED):
        self.l_toast.configure(text=text, text_color=color)
        self.after(6000, lambda: self.l_toast.configure(text=""))

    def _pause(self):
        self.sched.paused = not self.sched.paused
        self._show_paused()

    def _show_paused(self):
        self.l_status.configure(text="●  일시정지" if self.sched.paused else "●  감시 중",
                                text_color=WARN if self.sched.paused else GOOD)
        self.b_pause.configure(text="다시 시작" if self.sched.paused else "일시정지")

    def _poll(self):
        changed = False
        try:
            while True:
                kind, data = self.events.get_nowait()
                wp = self.pages["감시 목록"]
                if kind == "paused":                   # paused / resumed from Telegram
                    self._show_paused()
                    continue
                if kind == "progress":                 # live lines: no full refresh for these
                    self.progress_log.append(data)
                    del self.progress_log[:-400]
                    if data.get("frac") is not None:
                        self.progress_frac[data["watch_id"]] = data["frac"]
                    self.progress_last[data["watch_id"]] = data["text"]
                    continue
                if kind == "partial":
                    data["_flash"] = True
                    wp.live[data["watch_id"]] = data
                    if self.current == "감시 목록":
                        wp.update_live(data["watch_id"])
                    continue
                changed = True
                if kind == "start":
                    if self.progress_log and time.time() - self.progress_log[-1]["ts"] > 60:
                        self.progress_log.clear()           # a new round of checks: start a fresh log
                    wp.live.pop(data.get("watch_id"), None)
                    wp.start_busy()
                elif kind == "done":
                    wp.just_done.add(data.get("watch_id"))
                    wp.live.pop(data.get("watch_id"), None)

                if kind == "alert":
                    self.toast_status(data["title"], ACCENT)
                if kind == "fx":
                    self._load_fx(fetch=False)
                    self.refresh_all()
                if kind == "fuel":
                    self.refresh_all()
                if kind == "archived":
                    self.toast_status("지난 감시로 옮김: " + ", ".join(data.get("names", [])))
                    self.refresh_all()
                if kind in ("telegram_missing", "telegram_failed"):
                    msg = ("텔레그램이 설정되지 않아 알림을 못 보냈어요 · 설정에서 봇 토큰과 Chat ID를 넣어 주세요"
                           if kind == "telegram_missing" else f"텔레그램 전송 실패: {data.get('error', '')[:80]}")
                    self.toast_status(msg)
                if kind == "update":
                    pass
                    if self.current == "상태":
                        self.pages["상태"].refresh()
                if kind == "update_progress":
                    p_ = self.pages["상태"]
                    if getattr(p_, "l_upd", None) and p_.l_upd.winfo_exists():
                        p_.l_upd.configure(text=self.update_msg)
                        if not p_.l_upd.winfo_ismapped():
                            p_.l_upd.pack(anchor="w", padx=px(16), pady=px((0, 10)))
                if kind == "update_ready":
                    try:
                        updater.apply(data["path"])
                        self.after(300, self.quit_app)
                    except Exception as e:  # noqa: BLE001
                        self._updating = False
                        self.update_msg = f"설치 실패: {e}"
                        self.pages["상태"].refresh()
        except queue.Empty:
            pass
        if changed and self.current in ("감시 목록", "알림 기록") and self.state() != "withdrawn":
            if not getattr(self, "_refresh_job", None):   # at most one rebuild per second
                def run():
                    self._refresh_job = None
                    self.refresh_all()
                self._refresh_job = self.after(1000, run)
        self.after(150, self._poll)

    def _tick(self):  # keep "n분 전" labels fresh
        if self.current == "감시 목록" and self.state() != "withdrawn":
            self.refresh_all()
        self.after(60000, self._tick)

    # ---------------------------------------------------------------- tray
    def _start_tray(self):
        try:
            import pystray
            from PIL import Image
        except Exception:
            return
        try:
            img = Image.open(resource("assets/icon.png"))
        except Exception:
            img = Image.new("RGB", (64, 64), ACCENT)

        def on_open(icon, item):
            self.after(0, self.restore)

        def on_check(icon, item):
            for w in self.s.watches():
                if w["enabled"]:
                    self.sched.run_now(w["id"])

        def on_quit(icon, item):
            self.after(0, self.quit_app)

        menu = pystray.Menu(pystray.MenuItem("열기", on_open, default=True),
                            pystray.MenuItem("전체 지금 확인", on_check),
                            pystray.MenuItem("종료", on_quit))
        self.tray = pystray.Icon(APP_NAME, img, f"{APP_NAME} 특가 감시 중", menu)
        threading.Thread(target=self.tray.run, daemon=True).start()

    def hide(self):
        if self.tray:
            anim.fade_out(self, self.withdraw)
        else:
            self.quit_app()

    def restore(self):
        anim.fade_in(self)
        self.deiconify()
        self.lift()
        self.focus_force()
        self.refresh_all()

    def quit_app(self):
        self.sched.stop()
        if self.tray:
            try:
                self.tray.stop()
            except Exception:
                pass
        self.destroy()


def main(argv=None):
    argv = argv if argv is not None else sys.argv[1:]
    app = App(minimized="--minimized" in argv)
    app.mainloop()
