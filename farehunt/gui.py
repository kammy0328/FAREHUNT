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
from . import airlines, places
from .pickers import DateRangePicker, PlacePicker
from .scheduler import SALES_ID, Scheduler
from .sources import google as google_src

BG = "#0d0f13"
PANEL = "#14171d"
CARD = "#1a1e26"
CARD_HI = "#222733"
LINE = "#2a303c"
TEXT = "#e8eaef"
MUTED = "#a3abb9"
ACCENT = "#ff6a3d"
ACCENT_HI = "#ff8559"
GOOD = "#3ecf8e"
WARN = "#f5b041"
BAD = "#ef5350"
TIER_COLOR = {"mega": ACCENT, "deal": GOOD, "sale": "#5aa9ff"}
TIER_NAME = {"mega": "역대급", "deal": "특가", "sale": "공지"}


def resource(rel: str) -> str:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(base, rel)


def font(size=13, weight="normal"):
    fam = "Malgun Gothic" if sys.platform == "win32" else "Noto Sans CJK KR"
    return ctk.CTkFont(family=fam, size=size, weight=weight)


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
            "primary": dict(fg_color=ACCENT, hover_color=ACCENT_HI, text_color="#fff"),
            "ghost": dict(fg_color=CARD_HI, hover_color=LINE, text_color=TEXT),
            "danger": dict(fg_color="transparent", hover_color="#3a1f22", text_color=BAD),
        }
        super().__init__(master, text=text, command=command, width=width, height=32, corner_radius=8,
                         font=font(12, "bold"), **styles[kind], **kw)


class SmallBtn(ctk.CTkButton):
    def __init__(self, master, text, command=None, kind="ghost"):
        styles = {
            "primary": dict(fg_color=ACCENT, hover_color=ACCENT_HI, text_color="#fff"),
            "ghost": dict(fg_color=CARD_HI, hover_color=LINE, text_color=TEXT),
            "danger": dict(fg_color="transparent", hover_color="#3a1f22", text_color=BAD),
        }
        super().__init__(master, text=text, command=command, height=26, corner_radius=7,
                         width=max(44, 12 * len(text) + 14), font=font(11, "bold"), **styles[kind])


def label(master, text, size=13, color=TEXT, weight="normal", **kw):
    return ctk.CTkLabel(master, text=text, font=font(size, weight), text_color=color, **kw)


def entry(master, value="", width=200, placeholder="", show=None):
    e = ctk.CTkEntry(master, width=width, height=34, corner_radius=8, fg_color=PANEL, border_color=LINE,
                     text_color=TEXT, placeholder_text=placeholder, font=font(12), show=show)
    if value not in (None, ""):
        e.insert(0, str(value))
    return e


# ====================================================================== watch editor
class WatchEditor(ctk.CTkToplevel):
    HOURS = ["상관없음"] + [f"{h}시" for h in range(24)]
    PRESETS = [("상관없음", None), ("오전 6~12시", [6, 12]), ("낮 9~16시", [9, 16]),
               ("오후 12~18시", [12, 18]), ("저녁 17~23시", [17, 23])]
    INTERVALS = ["3", "6", "8", "12", "24", "48"]

    def __init__(self, app, watch: dict):
        super().__init__(app)
        self.app, self.w = app, dict(watch)
        self.title("감시 편집" if any(x["id"] == watch["id"] for x in app.s.watches()) else "감시 추가")
        self.geometry("680x860")
        self.minsize(640, 600)
        self.configure(fg_color=BG)
        self.transient(app)
        self.after(50, self.grab_set)
        w = self.w
        self.auto_name = w["name"] in ("새 감시", "") or w["name"] == self._auto_name(w["origin"], w["destination"], w["mode"])

        body = ctk.CTkScrollableFrame(self, fg_color=BG)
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
        ctk.CTkSegmentedButton(s, values=["날짜 지정", "상시 감시"], variable=self.mode,
                               command=lambda _: self._toggle_mode(), font=font(12, "bold"), height=34,
                               selected_color=ACCENT, selected_hover_color=ACCENT_HI,
                               unselected_color=CARD_HI, unselected_hover_color=LINE).pack(anchor="w")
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
            presets = self.PRESETS + ([("저녁~새벽 1시", [17, 1])] if key == "return_hours" else [])
            for name, val in presets:
                SmallBtn(pf, name, lambda a=a, b=b, v=val: (a.set(f"{v[0]}시" if v else "상관없음"),
                                                          b.set(f"{v[1]}시" if v else "상관없음"),
                                                          self._update_cost())).pack(side="left", padx=2)
            self.time_rows[key] = (a, b)
        self.l_wrap = label(s, "", 11, MUTED, wraplength=560, justify="left")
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
        Btn(bar, "취소", self.destroy).pack(side="right", padx=8)

        self._render_pairs()
        self._days_changed()
        self._pct_changed()
        self._toggle_mode()
        self.bind("<Button-1>", self._click_outside, add="+")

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
        c = estimate_monthly(w)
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
        self.destroy()


class ChartWindow(ctk.CTkToplevel):
    def __init__(self, app, w):
        super().__init__(app)
        from PIL import Image
        from . import chart
        self.title(f"가격 추이 · {w['name']}")
        self.configure(fg_color=BG)
        self.transient(app)
        img = chart.render(chart.watch_series(app.db, w), w["name"], chart.subtitle(w))
        cimg = ctk.CTkImage(light_image=img, dark_image=img, size=(960, 440))
        ctk.CTkLabel(self, image=cimg, text="").pack(padx=12, pady=12)
        self._img = cimg
        rows = [r for r in app.db.latest(w["id"], 12) if r["source"] in ("google", "skyscanner", "naver")]
        if rows:
            names = {"google": "구글", "skyscanner": "스카이스캐너", "naver": "네이버"}
            txt = "최근 사이트별 최저가  " + "  ·  ".join(
                f"{names[r['source']]} {fmt(r['price'])}" for r in sorted({r['source']: r for r in reversed(rows)}.values(), key=lambda r: r['price']))
            label(self, txt, 12, MUTED).pack(anchor="w", padx=18, pady=(0, 14))


# ====================================================================== pages
# ---------------------------------------------------------------- light-weight widgets for the cards
# Plain tk widgets (not canvas-drawn CTk ones) keep resizing and refreshing fast.
FAM = "Malgun Gothic" if sys.platform == "win32" else "Noto Sans CJK KR"
PITCH_COLOR = {"좁음": "#ff8a7a", "평균": "#c3c9d4", "넓음": "#5fe0a5"}


def T(parent, text, size=10, color=TEXT, bold=False, bg=CARD, **kw):
    return tk.Label(parent, text=text, font=(FAM, size, "bold" if bold else "normal"), fg=color, bg=bg,
                    anchor="w", justify="left", **kw)


def Chip(parent, text, fg="#fff", bg=GOOD, size=9):
    return tk.Label(parent, text=f" {text} ", font=(FAM, size, "bold"), fg=fg, bg=bg, padx=3, pady=1)


def LinkBtn(parent, text, command, kind="ghost", size=9):
    colors = {"primary": (ACCENT, ACCENT_HI, "#ffffff"), "ghost": (CARD_HI, LINE, TEXT),
              "danger": (CARD, "#3a1f22", BAD), "soft": ("#2b2f3a", "#363c4a", TEXT)}
    bg, hover, fg = colors[kind]
    b = tk.Label(parent, text=text, font=(FAM, size, "bold"), fg=fg, bg=bg, padx=10, pady=4, cursor="hand2")
    b.bind("<Button-1>", lambda _e: command())
    b.bind("<Enter>", lambda _e: b.configure(bg=hover))
    b.bind("<Leave>", lambda _e: b.configure(bg=bg))
    return b


def row(parent, bg=CARD, **pack):
    f = tk.Frame(parent, bg=bg)
    f.pack(fill="x", **pack)
    return f


def bag_chip(parent, extra, include_bag, bg):
    if not include_bag or "bag" not in (extra or {}):
        return Chip(parent, "수하물 별도", fg=TEXT, bg="#3a3f4b")
    if not extra.get("bag"):
        return Chip(parent, "위탁수하물 포함 운임", fg="#0d0f13", bg=GOOD)
    est = " 추정" if not extra.get("bag_known", True) else ""
    return Chip(parent, f"위탁수하물 +{extra['bag']:,.0f}원{est} 더한 가격", fg="#0d0f13", bg=WARN)


class WatchesPage(ctk.CTkFrame):
    NARROW = 1040

    def __init__(self, app):
        super().__init__(app.main, fg_color=BG)
        self.app = app
        self.expanded: set[str] = set()
        self.narrow = None
        self._imgs = []
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.pack(fill="x", padx=28, pady=(24, 4))
        label(head, "감시 목록", 22, weight="bold").pack(side="left")
        Btn(head, "+ 감시 추가", self.add, "primary", width=110).pack(side="right")
        Btn(head, "전체 지금 확인", self.check_all, width=120).pack(side="right", padx=8)
        self.l_usage = label(self, "", 12, MUTED)
        self.l_usage.pack(anchor="w", padx=28)
        self.list = ctk.CTkScrollableFrame(self, fg_color=BG)
        self.list.pack(fill="both", expand=True, padx=18, pady=10)
        self._resize_job = None
        self.wrap = 900
        self.bind("<Configure>", self._on_resize)

    # ---------------------------------------------------------------- layout
    def _on_resize(self, e):
        if self._resize_job:
            self.after_cancel(self._resize_job)
        self._resize_job = self.after(250, lambda: self._apply_width(e.width))

    def _apply_width(self, width):
        narrow = width < self.NARROW
        wrap = max(width - 150, 400)
        if narrow != self.narrow or abs(wrap - getattr(self, "wrap", 0)) > 80:
            self.narrow, self.wrap = narrow, wrap
            self.refresh()

    def add(self):
        WatchEditor(self.app, new_watch())

    def check_all(self):
        for w in self.app.s.watches():
            if w["enabled"]:
                self.app.sched.run_now(w["id"])
        self.app.toast_status("전체 확인을 대기열에 넣었어요")

    def refresh(self):
        y = self.list._parent_canvas.yview()[0] if self.list.winfo_children() else 0
        for c in self.list.winfo_children():
            c.destroy()
        self._imgs = []
        ws = self.app.s.watches()
        tot_g = sum(estimate_monthly(w)["google"] for w in ws if w["enabled"])
        tot_a = sum(estimate_monthly(w)["apify_usd"] for w in ws if w["enabled"])
        self.l_usage.configure(
            text=f"켜진 감시 기준 예상 월 사용량 · 구글 {tot_g}회 (무료 {SERPAPI_FREE}) · Apify ${tot_a:.2f} (무료 $5)",
            text_color=WARN if tot_g > SERPAPI_FREE or tot_a > 5 else MUTED)
        if not ws:
            label(self.list, "감시가 없어요. 오른쪽 위 '+ 감시 추가'를 눌러 주세요.", 13, MUTED).pack(pady=40)
        for w in ws:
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
    def _legs(self, parent, legs, bg):
        for i, leg in enumerate(legs or []):
            f = row(parent, bg, padx=12, pady=(2, 0))
            T(f, "가는 편" if i == 0 else "오는 편", 9, MUTED, bg=bg, width=6).pack(side="left")
            T(f, leg.get("flight") or "편명 미확인", 10, TEXT if leg.get("flight") else MUTED, True, bg=bg).pack(side="left")
            T(f, f"  {leg.get('airline', '')}", 10, TEXT, bg=bg).pack(side="left")
            dep, arr = leg.get("dep", ""), leg.get("arr", "")
            plus = "(+1)" if dep[:10] and arr[:10] and arr[:10] != dep[:10] else ""
            T(f, f"   {date_txt(dep[:10])} {dep[11:16]} {leg.get('from', '')} → {arr[11:16]}{plus} {leg.get('to', '')}",
              10, TEXT, True, bg=bg).pack(side="left")
            stops = "직항" if not leg.get("stops") else f"{leg['stops']}회 경유"
            m = leg.get("dur_min")
            dur = f" · {int(m) // 60}시간 {int(m) % 60:02d}분" if m else ""
            f = row(parent, bg, padx=12, pady=(0, 2))
            T(f, "", 9, MUTED, bg=bg, width=6).pack(side="left")
            T(f, f"{stops}{dur}", 9, MUTED, bg=bg).pack(side="left")
            p = airlines.pitch(leg)
            if p:
                txt = f"좌석 간격 {p['label']} · {p['inches']:.0f}인치 ({p['inches'] * 2.54:.0f}cm)" if p["source"] == "google" else \
                    f"좌석 간격 {p['label']} · {p['range'][0]}~{p['range'][1]}인치 (항공사 기준)"
                Chip(f, txt, fg="#0d0f13", bg=PITCH_COLOR[p["label"]], size=8).pack(side="left", padx=(8, 0))

    def _alts(self, parent, w, alts, bg):
        names = {"google": "구글", "skyscanner": "스카이스캐너", "naver": "네이버"}
        box = row(parent, bg, padx=10, pady=(6, 0))
        for a in alts:
            r = tk.Frame(box, bg="#1f232c")
            r.pack(fill="x", pady=2)
            top = row(r, "#1f232c", padx=8, pady=(5, 0))
            T(top, fmt(a["price"]), 11, TEXT, True, bg="#1f232c").pack(side="left")
            nm = names.get(a['source'], a['source'])
            T(top, f"   {a['agent'] if a.get('agent') and nm in a['agent'] else nm + (' · ' + a['agent'] if a.get('agent') else '')}",
              9, MUTED, bg="#1f232c").pack(side="left")
            bag_chip(top, a, w.get("include_bag"), "#1f232c").pack(side="left", padx=8)
            if a.get("url"):
                LinkBtn(top, "예약하기", lambda u=a["url"]: webbrowser.open(u), "primary", 8).pack(side="right")
            self._legs(r, a.get("legs"), "#1f232c")
            tk.Frame(r, bg="#1f232c", height=5).pack()

    def _offer_block(self, parent, w, r, d, kind_badge, badge_bg, links_):
        """Round-trip (or one-way) price block with legs, bag, seat pitch, buttons and other flights."""
        names = {"google": "구글", "skyscanner": "스카이스캐너", "naver": "네이버"}
        ex = d.get("extra") or {}
        box = tk.Frame(parent, bg=PANEL)
        box.pack(fill="x", pady=4)
        top = row(box, PANEL, padx=12, pady=(10, 0))
        Chip(top, kind_badge, bg=badge_bg).pack(side="left")
        T(top, f"  {fmt(r['price'])}", 16, TEXT, True, bg=PANEL).pack(side="left")
        T(top, f"   {date_txt(r['depart'], r['ret'])}", 11, TEXT, bg=PANEL).pack(side="left")
        bag_chip(top, ex, w.get("include_bag"), PANEL).pack(side="left", padx=10)
        sub = row(box, PANEL, padx=12, pady=(3, 2))
        src_name, agent = names.get(d.get("source"), ""), d.get("agent", "") or ""
        seller = agent if src_name and src_name in agent else " · ".join(x for x in [src_name, agent] if x)
        bagtxt = ""
        if "bag" in ex and ex.get("bag"):
            bagtxt = f"운임 {ex['base']:,.0f}원 + 수하물 {ex['bag']:,.0f}원  ·  "
        T(sub, f"{bagtxt}{seller} 최저  ·  {ago(r['ts'])}", 9, MUTED, bg=PANEL).pack(side="left")
        self._legs(box, ex.get("legs"), PANEL)
        bar = row(box, PANEL, padx=10, pady=(8, 10))
        LinkBtn(bar, "예약하기", lambda u=r["url"] or links_["스카이스캐너"]: webbrowser.open(u), "primary", 10).pack(side="left")
        for nm in ("네이버", "스카이스캐너", "구글"):
            LinkBtn(bar, nm, lambda u=links_[nm]: webbrowser.open(u), "soft").pack(side="left", padx=(6, 0))
        alts = [a for a in d.get("alts") or [] if a.get("price") != r["price"] or a.get("url") != r["url"]]
        if alts:
            k = f"{w['id']}|{r['key']}"
            open_ = k in self.expanded
            LinkBtn(bar, f"다른 항공편 {len(alts)}개 {'▴' if open_ else '▾'}",
                    lambda k=k: self._toggle_alts(k), "ghost").pack(side="right")
            if open_:
                self._alts(box, w, alts, PANEL)
                tk.Frame(box, bg=PANEL, height=8).pack()

    def _toggle_alts(self, k):
        self.expanded ^= {k}
        self.refresh()

    def _combo_block(self, parent, w, cal, d, links_, big):
        box = tk.Frame(parent, bg=PANEL)
        box.pack(fill="x", pady=4)
        top = row(box, PANEL, padx=12, pady=(10, 0))
        Chip(top, "편도 조합 후보", bg="#5b6170").pack(side="left")
        T(top, f"  {fmt(cal['price'])}", 15 if big else 13, TEXT, True, bg=PANEL).pack(side="left")
        T(top, f"   {date_txt(cal['depart'], cal['ret'])}", 11, TEXT, bg=PANEL).pack(side="left")
        for label_, date_, price, url in (("가는 편", cal["depart"], d.get("out"), d.get("out_url")),
                                         ("오는 편", cal["ret"], d.get("back"), d.get("back_url"))):
            f = row(box, PANEL, padx=12, pady=(5, 0))
            T(f, label_, 10, MUTED, bg=PANEL, width=6).pack(side="left")
            T(f, date_txt(date_), 10, TEXT, bg=PANEL, width=10).pack(side="left")
            T(f, fmt(price), 12, TEXT, True, bg=PANEL, width=11).pack(side="left")
            if url:
                LinkBtn(f, f"{label_} 예약", lambda u=url: webbrowser.open(u), "soft", 8).pack(side="left", padx=6)
        T(box, "편도 최저가 2장 합계  ·  시간대·수하물 조건 적용 전  ·  " + ago(cal["ts"]), 9, MUTED, bg=PANEL).pack(
            anchor="w", padx=12, pady=(5, 0))
        bar = row(box, PANEL, padx=10, pady=(8, 10))
        LinkBtn(bar, "왕복으로 검색", lambda: webbrowser.open(links_["스카이스캐너"]), "primary" if big else "ghost", 10).pack(side="left")
        LinkBtn(bar, "네이버", lambda: webbrowser.open(links_["네이버"]), "soft").pack(side="left", padx=6)

    def _card(self, w):
        db = self.app.db
        running = self.app.sched.running_id == w["id"]
        card = ctk.CTkFrame(self.list, fg_color=CARD, corner_radius=14, border_width=1,
                            border_color=ACCENT if running else LINE)
        card.pack(fill="x", padx=10, pady=8)
        inner = tk.Frame(card, bg=CARD)
        inner.pack(fill="both", expand=True, padx=14, pady=12)

        head = row(inner)
        sw = ctk.CTkSwitch(head, text="", width=40, progress_color=ACCENT, command=lambda: self._toggle(w),
                           bg_color=CARD)
        if w["enabled"]:
            sw.select()
        sw.pack(side="left")
        T(head, w["name"], 13, TEXT if w["enabled"] else MUTED, True).pack(side="left")
        if running:
            Chip(head, "확인 중", bg=ACCENT).pack(side="left", padx=8)
        LinkBtn(head, "삭제", lambda: self._delete(w), "danger").pack(side="right")
        LinkBtn(head, "편집", lambda: WatchEditor(self.app, w)).pack(side="right", padx=4)
        LinkBtn(head, "지금 확인", lambda: self._run(w)).pack(side="right", padx=4)

        cond = [f"{w['origin']} → {w['destination']} 왕복", "상시 감시" if w["mode"] == "flex" else "날짜 지정",
                f"{w['interval_hours']:g}시간마다"]
        if w.get("outbound_hours"):
            cond.append(f"가는 편 {w['outbound_hours'][0]}~{w['outbound_hours'][1]}시")
        if w.get("return_hours"):
            a, b = w["return_hours"]
            cond.append(f"오는 편 {a}~{'다음날 ' if int(a) > int(b) else ''}{b}시")
        cond.append("수하물 포함 비교" if w.get("include_bag") else "수하물 제외")
        on = [n for k, n in (("skyscanner", "스카이스캐너"), ("google", "구글"), ("naver", "네이버")) if w.get("sources", {}).get(k)]
        cond.append("조회: " + "·".join(on))
        T(inner, "   ·   ".join(cond), 9, MUTED, wraplength=self.wrap).pack(anchor="w", pady=(4, 8))

        body = row(inner)
        left = tk.Frame(body, bg=CARD)
        right = tk.Frame(body, bg=CARD)
        if self.narrow:
            left.pack(fill="x")
            right.pack(fill="x", pady=(6, 0))
        else:
            right.pack(side="right", anchor="n", padx=(12, 0))
            left.pack(side="left", fill="x", expand=True, anchor="n")

        if w["mode"] == "flex":
            rt = next(iter(self._latest(w, "best").values()), None)
            cal = next(iter(self._latest(w, "calendar").values()), None)
            if rt:
                self._offer_block(left, w, rt, self._detail(rt), "왕복 확인가", GOOD,
                                  all_links(w["origin"], w["destination"], rt["depart"], rt["ret"], w["adults"]))
            if cal:
                self._combo_block(left, w, cal, self._detail(cal),
                                  all_links(w["origin"], w["destination"], cal["depart"], cal["ret"], w["adults"]), not rt)
            if not rt and not cal:
                T(left, "아직 확인 전이에요. '지금 확인'을 누르면 바로 조회해요.", 10, MUTED, bg=CARD).pack(anchor="w", pady=10)
        else:
            latest = self._latest(w, "best")
            for p in w.get("date_pairs", []):
                dep, ret = p[0], (p[1] if len(p) > 1 else "")
                key = f"{dep}|{ret}" + ("|bag" if w.get("include_bag") else "")
                r = latest.get(key)
                links_ = all_links(w["origin"], w["destination"], dep, ret, w["adults"])
                if not r:
                    box = tk.Frame(left, bg=PANEL)
                    box.pack(fill="x", pady=4)
                    T(box, f"{date_txt(dep, ret)}  ·  아직 확인 전", 11, MUTED, bg=PANEL).pack(anchor="w", padx=12, pady=12)
                    continue
                self._offer_block(left, w, r, self._detail(r), "왕복" if ret else "편도", GOOD, links_)

        from . import chart
        img = chart.render(chart.watch_series(db, w), size=(400, 165), compact=True, bg=(26, 30, 38))
        photo = ImageTk.PhotoImage(img.resize((400, 165), Image.LANCZOS))
        self._imgs.append(photo)
        ch = tk.Label(right, image=photo, bg=CARD, cursor="hand2")
        ch.pack(anchor="ne")
        ch.bind("<Button-1>", lambda _e: ChartWindow(self.app, w))
        T(right, "그래프를 누르면 크게 보여요", 8, MUTED).pack(anchor="e")

        logs = [l for l in db.recent_logs(80) if l["watch_id"] == w["id"]][:1]
        if logs:
            l0 = logs[0]
            col = {"error": BAD, "warn": WARN}.get(l0["level"], MUTED)
            T(inner, f"마지막 확인 {ago(l0['ts'])}  ·  " + l0["message"].splitlines()[0][:140], 9, col,
              wraplength=self.wrap).pack(anchor="w", pady=(8, 0))

    def _toggle(self, w):
        w["enabled"] = not w["enabled"]
        self.app.s.upsert_watch(w)
        self.refresh()

    def _run(self, w):
        self.app.sched.run_now(w["id"])
        self.app.toast_status(f"'{w['name']}' 확인을 시작해요")

    def _delete(self, w):
        d = ctk.CTkInputDialog(text=f"'{w['name']}' 감시를 삭제할까요?\n삭제하려면 '삭제'라고 입력하세요.", title="삭제 확인")
        if (d.get_input() or "").strip() == "삭제":
            self.app.s.delete_watch(w["id"])
            self.refresh()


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
        self.tab = ctk.CTkSegmentedButton(head, values=["알림", "작업 로그"], command=lambda _: self.refresh(),
                                          font=font(12, "bold"), selected_color=ACCENT,
                                          selected_hover_color=ACCENT_HI, unselected_color=CARD_HI)
        self.tab.set("알림")
        self.tab.pack(side="right")
        self.list = ctk.CTkScrollableFrame(self, fg_color=BG)
        self.list.pack(fill="both", expand=True, padx=18, pady=10)

    def refresh(self):
        for c in self.list.winfo_children():
            c.destroy()
        names = {w["id"]: w["name"] for w in self.app.s.watches()}
        names[SALES_ID] = "특가 공지"
        if self.tab.get() == "알림":
            rows = self.app.db.recent_alerts(150)
            if not rows:
                label(self.list, "아직 알림이 없어요.", 13, MUTED).pack(pady=40)
            for a in rows:
                c = ctk.CTkFrame(self.list, fg_color=CARD, corner_radius=10)
                c.pack(fill="x", padx=10, pady=4)
                col = TIER_COLOR.get(a["tier"], MUTED)
                ctk.CTkLabel(c, text=TIER_NAME.get(a["tier"], a["tier"]), font=font(11, "bold"), text_color="#fff",
                             fg_color=col, corner_radius=6, width=56).pack(side="left", padx=12, pady=12)
                label(c, a["title"] or "", 13, weight="bold").pack(side="left")
                label(c, dt.datetime.fromtimestamp(a["ts"]).strftime("%m/%d %H:%M"), 11, MUTED).pack(side="left", padx=10)
                if a.get("url"):
                    Btn(c, "열기", lambda u=a["url"]: webbrowser.open(u), width=56).pack(side="right", padx=10)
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

        c = section("위탁수하물 요금표", "1인·편도·첫 번째 위탁수하물 사전 구매 요금(원). 0이면 운임에 포함. 2026년 가을 일본 노선 기준이라 "
                    "가끔 항공사 홈페이지에서 확인해 고쳐주세요. 목록에 없는 항공사는 40,000원으로 추정해요.")
        from .baggage import table_to_text
        self.t_bag = ctk.CTkTextbox(c, height=170, fg_color=PANEL, border_color=LINE, border_width=1,
                                    font=font(12), text_color=TEXT)
        self.t_bag.pack(fill="x", padx=16, pady=(0, 14))
        self.t_bag.insert("1.0", table_to_text(s.get("bag_fees") or []))

        c = section("앱", f"버전 {VERSION} · 데이터 위치 {DB_PATH.parent}")
        self.v_toast = ctk.BooleanVar(value=s.get("toast", True))
        self.v_auto = ctk.BooleanVar(value=autostart_enabled())
        self.v_min = ctk.BooleanVar(value=s.get("start_minimized", False))
        for v, t in ((self.v_toast, "윈도우 알림 띄우기"), (self.v_auto, "윈도우 시작할 때 자동 실행 (트레이로)"),
                     (self.v_min, "실행하면 트레이로 바로 숨기기")):
            ctk.CTkCheckBox(c, text=t, variable=v, font=font(12), fg_color=ACCENT,
                            hover_color=ACCENT_HI).pack(anchor="w", padx=16, pady=(0, 10))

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
        s.set("start_minimized", self.v_min.get())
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
                self.after(0, lambda: self._msg(f"{fail}: {e}", BAD))
        threading.Thread(target=run, daemon=True).start()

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
class App(ctk.CTk):
    def __init__(self, minimized=False):
        ctk.set_appearance_mode("dark")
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

        side = ctk.CTkFrame(self, fg_color=PANEL, width=210, corner_radius=0)
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        label(side, "FAREHUNT", 22, ACCENT, "bold").pack(anchor="w", padx=22, pady=(26, 0))
        label(side, "항공권 특가 감시", 12, MUTED).pack(anchor="w", padx=22, pady=(0, 24))
        self.main = ctk.CTkFrame(self, fg_color=BG, corner_radius=0)
        self.main.pack(side="left", fill="both", expand=True)

        self.pages = {"감시 목록": WatchesPage(self), "특가 공지": SalesPage(self),
                      "알림 기록": AlertsPage(self), "설정": SettingsPage(self)}
        self.nav = {}
        for name in self.pages:
            b = ctk.CTkButton(side, text=name, anchor="w", height=40, corner_radius=8, font=font(13, "bold"),
                              fg_color="transparent", hover_color=CARD, text_color=MUTED,
                              command=lambda n=name: self.show(n))
            b.pack(fill="x", padx=12, pady=2)
            self.nav[name] = b

        bottom = ctk.CTkFrame(side, fg_color="transparent")
        bottom.pack(side="bottom", fill="x", padx=16, pady=16)
        self.l_status = label(bottom, "● 감시 중", 12, GOOD)
        self.l_status.pack(anchor="w")
        self.b_pause = Btn(bottom, "일시정지", self._pause, width=170)
        self.b_pause.pack(anchor="w", pady=(8, 0))
        self.l_toast = label(bottom, "", 11, MUTED, wraplength=170, justify="left")
        self.l_toast.pack(anchor="w", pady=(8, 0))

        self.current = None
        self.show("감시 목록" if (self.s.get("apify_token") or self.s.get("serpapi_key")) else "설정")
        self.tray = None
        self.protocol("WM_DELETE_WINDOW", self.hide)
        self._start_tray()
        self.sched.start()
        self.after(500, self._poll)
        self.after(30000, self._tick)
        if minimized or self.s.get("start_minimized"):
            self.after(200, self.hide)

    # ---------------------------------------------------------------- nav / status
    def show(self, name):
        if self.current:
            self.pages[self.current].pack_forget()
        self.current = name
        for n, b in self.nav.items():
            b.configure(fg_color=CARD if n == name else "transparent", text_color=TEXT if n == name else MUTED)
        p = self.pages[name]
        p.pack(fill="both", expand=True)
        if hasattr(p, "refresh"):
            p.refresh()

    def refresh_all(self):
        p = self.pages[self.current]
        if hasattr(p, "refresh"):
            p.refresh()

    def toast_status(self, text, color=MUTED):
        self.l_toast.configure(text=text, text_color=color)
        self.after(6000, lambda: self.l_toast.configure(text=""))

    def _pause(self):
        self.sched.paused = not self.sched.paused
        self.l_status.configure(text="● 일시정지" if self.sched.paused else "● 감시 중",
                                text_color=WARN if self.sched.paused else GOOD)
        self.b_pause.configure(text="다시 시작" if self.sched.paused else "일시정지")

    def _poll(self):
        changed = False
        try:
            while True:
                kind, data = self.events.get_nowait()
                changed = True
                if kind == "alert":
                    self.toast_status(data["title"], ACCENT)
        except queue.Empty:
            pass
        if changed and self.current in ("감시 목록", "알림 기록") and self.state() != "withdrawn":
            if not getattr(self, "_refresh_job", None):   # at most one rebuild per second
                def run():
                    self._refresh_job = None
                    self.refresh_all()
                self._refresh_job = self.after(1000, run)
        self.after(700, self._poll)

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
            self.withdraw()
        else:
            self.quit_app()

    def restore(self):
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
