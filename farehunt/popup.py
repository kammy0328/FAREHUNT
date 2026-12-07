"""Common look and motion for every popup window (editor, calendar, chart, date picker, confirm).

* title bar painted in the app's own colours (Windows 11 caption colour; dark mode on Windows 10)
* the app icon instead of the toolkit's default
* placed centred over the window it came from (kept on screen)
* opens with a short fade + slide up, closes with a quick fade
"""
from __future__ import annotations

import os
import sys
import tkinter as tk

from . import anim

BG_HEX = "#0b0c0f"
TEXT_HEX = "#eceef2"
LINE_HEX = "#262a32"


def _colorref(hex_):
    h = hex_.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return r | (g << 8) | (b << 16)


def paint_titlebar(win):
    if sys.platform != "win32":
        return
    try:
        import ctypes
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id())
        dwm = ctypes.windll.dwmapi
        for attr, val in ((20, 1), (19, 1), (35, _colorref(BG_HEX)), (36, _colorref(TEXT_HEX)),
                          (34, _colorref(LINE_HEX))):
            v = ctypes.c_int(val)
            dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), ctypes.sizeof(v))
    except Exception:  # noqa: BLE001
        pass


def _icon(win):
    try:
        base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        win.iconbitmap(os.path.join(base, "assets", "icon.ico"))
    except Exception:  # noqa: BLE001
        pass


def open_popup(win, parent, ms: int = 200, slide: int = 14):
    """Call at the end of a popup's __init__, after its contents are built."""
    try:
        win.attributes("-alpha", 0.0)
    except tk.TclError:
        pass
    win.withdraw()
    win.update_idletasks()
    root = parent.winfo_toplevel()
    w = max(win.winfo_reqwidth(), win.winfo_width())
    h = max(win.winfo_reqheight(), win.winfo_height())
    sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
    x = root.winfo_rootx() + (root.winfo_width() - w) // 2
    y = root.winfo_rooty() + max((root.winfo_height() - h) // 3, 24)
    x = min(max(x, 8), max(sw - w - 8, 8))
    y = min(max(y, 8), max(sh - h - 48, 8))
    tk.Wm.wm_geometry(win, f"+{x}+{y + slide}")
    win.deiconify()
    paint_titlebar(win)
    win.after(260, lambda: (_icon(win), paint_titlebar(win)))     # the toolkit sets its own icon at ~200 ms
    win.protocol("WM_DELETE_WINDOW", lambda: close_popup(win))
    win.bind("<Escape>", lambda _e: close_popup(win), add="+")
    steps = max(1, ms // anim.FRAME_MS)

    def step(i=1):
        try:
            k = anim.ease_out(i / steps)
            win.attributes("-alpha", k)
            tk.Wm.wm_geometry(win, f"+{x}+{y + round(slide * (1 - k))}")
        except tk.TclError:
            return
        if i < steps:
            win.after(anim.FRAME_MS, step, i + 1)
    win.after(10, step)
    try:
        win.lift()
        win.focus_force()
    except tk.TclError:
        pass


def close_popup(win, ms: int = 130, then=None):
    if getattr(win, "_closing", False):
        return
    win._closing = True
    steps = max(1, ms // anim.FRAME_MS)
    try:
        x, y = win.winfo_x(), win.winfo_y()
    except tk.TclError:
        return

    def step(i=1):
        try:
            k = i / steps
            win.attributes("-alpha", 1 - k)
            tk.Wm.wm_geometry(win, f"+{x}+{y + round(6 * k)}")
        except tk.TclError:
            return
        if i < steps:
            win.after(anim.FRAME_MS, step, i + 1)
        else:
            try:
                win.grab_release()
            except tk.TclError:
                pass
            win.destroy()
            if then:
                then()
    step()
