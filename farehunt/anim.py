"""Small, cheap animations for Tk: color tweens, window fades, pulses and number count-ups.

Everything runs on Tk's after() loop, cancels itself when a widget is destroyed, and replaces an
animation already running on the same widget+property so hovering quickly never stacks tweens.
"""
from __future__ import annotations

import tkinter as tk

FRAME_MS = 16
_jobs: dict[tuple[int, str], str] = {}


def _hex(c: str) -> tuple[int, int, int]:
    c = c.lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


def mix(a: str, b: str, t: float) -> str:
    ra, ga, ba = _hex(a)
    rb, gb, bb = _hex(b)
    return "#%02x%02x%02x" % (round(ra + (rb - ra) * t), round(ga + (gb - ga) * t), round(ba + (bb - ba) * t))


def ease_out(t: float) -> float:
    return 1 - (1 - t) ** 3


def _cancel(widget, prop):
    key = (id(widget), prop)
    job = _jobs.pop(key, None)
    if job:
        try:
            widget.after_cancel(job)
        except tk.TclError:
            pass
    return key


def tween_color(widget, prop: str, to: str, ms: int = 140):
    """Animate a color option (bg / fg) of a plain tk widget."""
    key = _cancel(widget, prop)
    try:
        start = widget.cget(prop)
        if not start.startswith("#") or len(start) != 7:
            widget.configure(**{prop: to})
            return
    except tk.TclError:
        return
    steps = max(1, ms // FRAME_MS)

    def step(i=1):
        try:
            widget.configure(**{prop: mix(start, to, ease_out(i / steps))})
        except tk.TclError:
            _jobs.pop(key, None)
            return
        if i < steps:
            _jobs[key] = widget.after(FRAME_MS, step, i + 1)
        else:
            _jobs.pop(key, None)
    step()


def hover(widget, prop: str, normal: str, over: str, ms: int = 120):
    widget.bind("<Enter>", lambda _e: tween_color(widget, prop, over, ms), add="+")
    widget.bind("<Leave>", lambda _e: tween_color(widget, prop, normal, ms), add="+")


def fade_in(win, ms: int = 180, to: float = 1.0):
    """Fade a toplevel window in (no-op where the window manager has no alpha)."""
    try:
        win.attributes("-alpha", 0.0)
    except tk.TclError:
        return
    steps = max(1, ms // FRAME_MS)

    def step(i=1):
        try:
            win.attributes("-alpha", to * ease_out(i / steps))
        except tk.TclError:
            return
        if i < steps:
            win.after(FRAME_MS, step, i + 1)
    win.after(10, step)


def fade_out(win, then, ms: int = 140):
    try:
        a0 = float(win.attributes("-alpha"))
    except (tk.TclError, ValueError):
        then()
        return
    steps = max(1, ms // FRAME_MS)

    def step(i=1):
        try:
            win.attributes("-alpha", a0 * (1 - i / steps))
        except tk.TclError:
            return
        if i < steps:
            win.after(FRAME_MS, step, i + 1)
        else:
            then()
            try:
                win.attributes("-alpha", 1.0)
            except tk.TclError:
                pass
    step()


def pulse(widget, prop: str, a: str, b: str, period_ms: int = 1400):
    """Breathe between two colors until the widget is destroyed."""
    steps = max(2, period_ms // (FRAME_MS * 3))
    key = _cancel(widget, prop + ":pulse")

    def step(i=0):
        t = i / steps
        k = 0.5 - 0.5 * __import__("math").cos(2 * __import__("math").pi * t)
        try:
            widget.configure(**{prop: mix(a, b, k)})
        except tk.TclError:
            _jobs.pop(key, None)
            return
        _jobs[key] = widget.after(FRAME_MS * 3, step, (i + 1) % steps)
    step()


def count_to(widget, start: float, end: float, fmt, ms: int = 520):
    """Roll a number label from start to end (used when a price changes)."""
    key = _cancel(widget, "text")
    steps = max(1, ms // FRAME_MS)

    def step(i=1):
        v = start + (end - start) * ease_out(i / steps)
        try:
            widget.configure(text=fmt(v if i < steps else end))
        except tk.TclError:
            _jobs.pop(key, None)
            return
        if i < steps:
            _jobs[key] = widget.after(FRAME_MS, step, i + 1)
        else:
            _jobs.pop(key, None)
    step()


def flash(widget, prop: str, highlight: str, normal: str, ms: int = 900):
    """Briefly tint then settle back (e.g. a price that just dropped)."""
    try:
        widget.configure(**{prop: highlight})
    except tk.TclError:
        return
    widget.after(120, lambda: tween_color(widget, prop, normal, ms))
