"""The app's own typeface: Pretendard JP (SIL OFL), bundled so text looks the same on every PC and in
both languages (Hangul, kana and kanji in one family - no mixed fallback fonts, no broken glyphs).
Loaded privately for this process only; nothing is installed into Windows."""
from __future__ import annotations

import os
import subprocess
import sys

REG, SEMI = "Pretendard JP", "Pretendard JP SemiBold"
FILES = {"regular": "PretendardJP-Regular.ttf", "bold": "PretendardJP-SemiBold.ttf"}
STATE = {"ok": False, "tried": False}


def _dir() -> str:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(base, "assets", "fonts")


def file(bold: bool = False) -> str | None:
    p = os.path.join(_dir(), FILES["bold" if bold else "regular"])
    return p if os.path.exists(p) else None


def load() -> bool:
    """Make the bundled font usable by Tk. Call before the first window is created."""
    if STATE["tried"]:
        return STATE["ok"]
    STATE["tried"] = True
    paths = [file(False), file(True)]
    if not all(paths):
        return False
    try:
        if sys.platform == "win32":
            import ctypes
            add = ctypes.windll.gdi32.AddFontResourceExW
            STATE["ok"] = all(add(p, 0x10, 0) > 0 for p in paths)        # FR_PRIVATE
        else:                                                             # dev machines: only if installed
            out = subprocess.run(["fc-list", ":", "family"], capture_output=True, text=True, timeout=5).stdout
            STATE["ok"] = SEMI in out
    except Exception:  # noqa: BLE001
        STATE["ok"] = False
    return STATE["ok"]


def family(bold: bool = False, fallback: str = "") -> tuple[str, str]:
    """(family, weight) for Tk."""
    if STATE["ok"]:
        return (SEMI if bold else REG), "normal"
    return fallback, ("bold" if bold else "normal")
