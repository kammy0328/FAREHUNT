"""Input widgets for the watch editor: place search (초성 지원) and a date-range calendar."""
from __future__ import annotations

import calendar
import datetime as dt
import sys

import customtkinter as ctk

from . import popup

from . import places

BG = "#0b0c0f"
PANEL = "#15171c"
CARD = "#15171c"
CARD_HI = "#1d2027"
LINE = "#262a32"
TEXT = "#eceef2"
MUTED = "#9aa1ad"
ACCENT = "#ff6a3d"
ACCENT_HI = "#ff8559"
RANGE = "#3a2219"
SUN = "#ff7b7b"
SAT = "#7fb2ff"
WEEK = "월화수목금토일"


def font(size=13, weight="normal"):
    from . import fonts
    fam, wt = fonts.family(weight == "bold", "Malgun Gothic" if sys.platform == "win32" else "Noto Sans CJK KR")
    return ctk.CTkFont(family=fam, size=size, weight=wt)


def date_label(d: dt.date) -> str:
    return f"{d.month}/{d.day}({WEEK[d.weekday()]})"


# ====================================================================== place picker
class PlacePicker(ctk.CTkFrame):
    """Entry with live suggestions. Type 한글, 초성(ㅇㅅㅋ), English, IATA code or a country name."""

    def __init__(self, master, overlay_root, title: str, code: str = "", on_change=None, width=250, exclude=None):
        super().__init__(master, fg_color="transparent")
        self.exclude = exclude  # callable -> code to hide (the other end of the route)
        self.root = overlay_root
        self.on_change = on_change or (lambda: None)
        self.code = (code or "").upper()
        self.items: list[places.Place] = []
        self.sel = 0
        self.popup = None

        ctk.CTkLabel(self, text=title, font=font(12), text_color=MUTED).pack(anchor="w")
        self.var = ctk.StringVar(value=places.describe(self.code))
        self.entry = ctk.CTkEntry(self, textvariable=self.var, width=width, height=40, corner_radius=9,
                                  fg_color=PANEL, border_color=LINE, text_color=TEXT, font=font(14, "bold"),
                                  placeholder_text="도시·공항·국가 (ㅇㅅㅋ 가능)")
        self.entry.pack(anchor="w", pady=(3, 0))
        self.l_detail = ctk.CTkLabel(self, text=self._detail(), font=font(11), text_color=MUTED, height=18)
        self.l_detail.pack(anchor="w")

        self.entry.bind("<KeyRelease>", self._on_key)
        self.entry.bind("<FocusIn>", lambda _e: self.after(10, self._focus_in))
        self.entry.bind("<Down>", lambda _e: self._move(1))
        self.entry.bind("<Up>", lambda _e: self._move(-1))
        self.entry.bind("<Return>", lambda _e: self._pick_selected())
        self.entry.bind("<Escape>", lambda _e: self.close())
        self.entry.bind("<FocusOut>", lambda _e: self.after(200, self._focus_out))

    def _detail(self):
        p = places.BY_CODE.get(self.code)
        return p.detail if p else ("직접 입력한 코드" if self.code else "")

    def get(self) -> str:
        return self.code

    def set(self, code: str):
        self.code = code.upper()
        self.var.set(places.describe(self.code))
        self.l_detail.configure(text=self._detail())
        self.on_change()

    # ---------------------------------------------------------- suggestions
    def _focus_in(self):
        self.entry.select_range(0, "end")
        self.show(places.search(""), "인기 도시")

    def _focus_out(self):
        if self.popup and self.root.focus_get() is not self.entry._entry:
            self._commit_typed()
            self.close()

    def _commit_typed(self):
        t = self.var.get().strip()
        if t == places.describe(self.code):
            return
        hits = places.search(t, 1)
        if hits:
            self.set(hits[0].code)
        elif len(t) == 3 and t.isalpha():
            self.set(t)
        else:
            self.var.set(places.describe(self.code))

    def _on_key(self, e):
        if e.keysym in ("Up", "Down", "Return", "Escape", "Tab"):
            return
        q = self.var.get()
        self.show(places.search(q, 8), None if q.strip() else "인기 도시")

    def show_country(self, country: str):
        self.entry.focus_set()
        self.after(30, lambda: self.show(places.in_country(country), country))

    def show(self, items, heading=None):
        self.close()
        other = self.exclude() if self.exclude else ""
        self.items, self.sel = [p for p in items if p.code != other], 0
        if not self.items:
            return
        self.root.update_idletasks()
        x = self.entry.winfo_rootx() - self.root.winfo_rootx()
        y = self.entry.winfo_rooty() - self.root.winfo_rooty() + self.entry.winfo_height() + 4
        h = min(50 * len(self.items) + (26 if heading else 0) + 10, 340)
        self.popup = ctk.CTkFrame(self.root, fg_color=CARD_HI, corner_radius=10, border_width=1,
                                  border_color=LINE, width=360, height=h)
        self.popup.pack_propagate(False)
        inner = ctk.CTkScrollableFrame(self.popup, fg_color=CARD_HI, corner_radius=0) if len(self.items) > 6 \
            else ctk.CTkFrame(self.popup, fg_color=CARD_HI, corner_radius=0)
        inner.pack(fill="both", expand=True, padx=4, pady=4)
        if heading:
            ctk.CTkLabel(inner, text=heading, font=font(11, "bold"), text_color=MUTED, height=20).pack(
                anchor="w", padx=8)
        self.rows = []
        for p in self.items:
            row = ctk.CTkFrame(inner, fg_color="transparent", corner_radius=7, height=46, cursor="hand2")
            row.pack(fill="x", padx=2, pady=1)
            top = ctk.CTkLabel(row, text=f"{p.name}   {p.code}", font=font(13, "bold"), text_color=TEXT,
                               anchor="w", height=20)
            top.pack(anchor="w", padx=10, pady=(5, 0))
            sub = ctk.CTkLabel(row, text=p.detail, font=font(11), text_color=MUTED, anchor="w", height=16)
            sub.pack(anchor="w", padx=10, pady=(0, 5))
            for wdg in (row, top, sub):
                wdg.bind("<Button-1>", lambda _e, c=p.code: self._pick(c))
                wdg.bind("<Enter>", lambda _e, r=row: r.configure(fg_color=LINE))
                wdg.bind("<Leave>", lambda _e, r=row, i=len(self.rows): r.configure(
                    fg_color=LINE if i == self.sel else "transparent"))
            self.rows.append(row)
        self._highlight()
        self.popup.place(x=x, y=y)
        self.popup.lift()

    def _highlight(self):
        for i, b in enumerate(getattr(self, "rows", [])):
            b.configure(fg_color=LINE if i == self.sel else "transparent")

    def _move(self, d):
        if self.popup and self.items:
            self.sel = (self.sel + d) % len(self.items)
            self._highlight()
        return "break"

    def _pick_selected(self):
        if self.popup and self.items:
            self._pick(self.items[self.sel].code)
        else:
            self._commit_typed()
        return "break"

    def _pick(self, code):
        self.set(code)
        self.close()
        self.root.focus_set()

    def close(self):
        if self.popup:
            self.popup.destroy()
            self.popup = None


# ====================================================================== date range picker
class DateRangePicker(ctk.CTkToplevel):
    """Two-month calendar. Click the departure day, then the return day."""

    def __init__(self, master, on_done, start: dt.date | None = None, end: dt.date | None = None):
        super().__init__(master)
        self.title("날짜 선택")
        self.attributes("-alpha", 0.0)
        self.configure(fg_color=BG)
        self.resizable(False, False)
        self.transient(master)
        self.after(50, self.grab_set)
        self.on_done = on_done
        self.today = dt.date.today()
        self.start, self.end = start, end
        base = start or self.today
        self.month = dt.date(base.year, base.month, 1)
        self.oneway = ctk.BooleanVar(value=False)

        head = ctk.CTkFrame(self, fg_color="transparent")
        head.pack(fill="x", padx=16, pady=(14, 4))
        ctk.CTkButton(head, text="‹", width=36, height=32, fg_color=CARD_HI, hover_color=LINE, font=font(16, "bold"),
                      command=lambda: self._shift(-1)).pack(side="left")
        ctk.CTkButton(head, text="›", width=36, height=32, fg_color=CARD_HI, hover_color=LINE, font=font(16, "bold"),
                      command=lambda: self._shift(1)).pack(side="right")
        self.l_hint = ctk.CTkLabel(head, text="", font=font(13, "bold"), text_color=TEXT)
        self.l_hint.pack()

        self.grid_frame = ctk.CTkFrame(self, fg_color="transparent")
        self.grid_frame.pack(padx=12, pady=4)

        foot = ctk.CTkFrame(self, fg_color="transparent")
        foot.pack(fill="x", padx=16, pady=(6, 14))
        ctk.CTkCheckBox(foot, text="편도", variable=self.oneway, font=font(12), fg_color=ACCENT,
                        hover_color=ACCENT_HI, command=self._render).pack(side="left")
        ctk.CTkButton(foot, text="추가", width=80, height=34, fg_color=ACCENT, hover_color=ACCENT_HI,
                      font=font(12, "bold"), command=self._done).pack(side="right")
        ctk.CTkButton(foot, text="취소", width=70, height=34, fg_color=CARD_HI, hover_color=LINE,
                      font=font(12, "bold"), command=lambda: popup.close_popup(self)).pack(side="right", padx=8)
        self._render()
        popup.open_popup(self, master)

    def _shift(self, n):
        y, m = self.month.year, self.month.month + n
        y, m = y + (m - 1) // 12, (m - 1) % 12 + 1
        if dt.date(y, m, 1) < dt.date(self.today.year, self.today.month, 1):
            return
        self.month = dt.date(y, m, 1)
        self._render()

    def _click(self, d):
        if self.oneway.get():
            self.start, self.end = d, None
        elif self.start is None or self.end is not None or d < self.start:
            self.start, self.end = d, None
        else:
            self.end = d
        self._render()

    def _render(self):
        for c in self.grid_frame.winfo_children():
            c.destroy()
        for k in range(2):
            y, m = self.month.year, self.month.month + k
            y, m = y + (m - 1) // 12, (m - 1) % 12 + 1
            self._month(self.grid_frame, y, m).grid(row=0, column=k, padx=8, sticky="n")
        if self.oneway.get():
            self.end = None
        if self.start and self.end:
            n = (self.end - self.start).days
            hint = f"{date_label(self.start)} → {date_label(self.end)}  ·  {n}박 {n + 1}일"
        elif self.start:
            hint = f"{date_label(self.start)} 출발" + ("  ·  편도" if self.oneway.get() else "  ·  귀국일을 골라주세요")
        else:
            hint = "가는 날을 골라주세요"
        self.l_hint.configure(text=hint)

    def _month(self, parent, y, m):
        f = ctk.CTkFrame(parent, fg_color=CARD, corner_radius=12)
        ctk.CTkLabel(f, text=f"{y}년 {m}월", font=font(13, "bold"), text_color=TEXT).grid(
            row=0, column=0, columnspan=7, pady=(10, 4))
        for i, w in enumerate("월화수목금토일"):
            ctk.CTkLabel(f, text=w, width=38, font=font(11), text_color=SAT if i == 5 else SUN if i == 6 else MUTED
                         ).grid(row=1, column=i)
        for r, week in enumerate(calendar.Calendar(firstweekday=0).monthdatescalendar(y, m)):
            for c, d in enumerate(week):
                if d.month != m:
                    ctk.CTkLabel(f, text="", width=38, height=34).grid(row=r + 2, column=c)
                    continue
                past = d <= self.today
                edge = d in (self.start, self.end)
                inside = self.start and self.end and self.start < d < self.end
                color = MUTED if past else (SAT if c == 5 else SUN if c == 6 else TEXT)
                b = ctk.CTkButton(f, text=str(d.day), width=38, height=34, corner_radius=8,
                                  fg_color=ACCENT if edge else RANGE if inside else "transparent",
                                  hover_color=LINE, text_color="#fff" if edge else color, font=font(12),
                                  state="disabled" if past else "normal",
                                  command=lambda d=d: self._click(d))
                b.grid(row=r + 2, column=c, padx=1, pady=1)
        ctk.CTkLabel(f, text="", height=6).grid(row=9, column=0)
        return f

    def _done(self):
        if not self.start:
            self.l_hint.configure(text="가는 날을 먼저 골라주세요", text_color=ACCENT)
            return
        if not self.oneway.get() and not self.end:
            self.l_hint.configure(text="귀국일도 골라주세요 (편도면 '편도' 체크)", text_color=ACCENT)
            return
        self.on_done(self.start.isoformat(), self.end.isoformat() if self.end else "")
        popup.close_popup(self)
