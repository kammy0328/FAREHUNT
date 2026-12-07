"""Update FAREHUNT from GitHub Releases, from inside the app (only when the user presses the button).

The new exe is downloaded next to Windows' temp files, then a tiny script waits until this process
has exited, copies it over the running exe (retrying while Windows still holds the file) and starts it.
Data lives in %APPDATA%\\FAREHUNT, so watches and history are untouched (and backed up on first start).
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile

import requests

REPO = "kammy0328/FAREHUNT"
API = f"https://api.github.com/repos/{REPO}/releases/latest"


def _ver(s: str) -> tuple:
    nums = re.findall(r"\d+", s or "")
    return tuple(int(x) for x in nums[:3])


def latest() -> dict | None:
    r = requests.get(API, timeout=15, headers={"Accept": "application/vnd.github+json"})
    if r.status_code != 200:
        return None
    j = r.json()
    exe = next((a for a in j.get("assets", []) if a["name"].lower().endswith(".exe")), None)
    return {"tag": j.get("tag_name", ""), "version": ".".join(map(str, _ver(j.get("tag_name", "")))),
            "url": exe["browser_download_url"] if exe else None, "size": exe["size"] if exe else 0,
            "page": j.get("html_url"), "notes": (j.get("body") or "").strip()[:600],
            "published": j.get("published_at", "")}


def is_newer(info: dict | None, current: str) -> bool:
    return bool(info and info.get("url") and _ver(info["version"]) > _ver(current))


def can_self_update() -> bool:
    return sys.platform == "win32" and getattr(sys, "frozen", False)


def download(info: dict, progress=None) -> str:
    path = os.path.join(tempfile.gettempdir(), "FAREHUNT_update.exe")
    with requests.get(info["url"], stream=True, timeout=60) as r:
        r.raise_for_status()
        total = int(r.headers.get("content-length") or info.get("size") or 0)
        done = 0
        with open(path, "wb") as f:
            for chunk in r.iter_content(256 * 1024):
                f.write(chunk)
                done += len(chunk)
                if progress and total:
                    progress(done / total)
    if os.path.getsize(path) < 5_000_000:
        raise RuntimeError("받은 파일이 너무 작아요")
    return path


def apply(new_exe: str):
    """Start the swap script; the caller must quit the app right after."""
    exe = sys.executable
    script = os.path.join(tempfile.gettempdir(), "FAREHUNT_update.cmd")
    with open(script, "w", encoding="mbcs" if sys.platform == "win32" else "utf-8") as f:
        f.write(f"""@echo off
set n=0
:copy
timeout /t 1 /nobreak >nul
copy /y "{new_exe}" "{exe}" >nul 2>&1 && goto ok
set /a n+=1
if %n% geq 40 goto done
goto copy
:ok
del "{new_exe}" >nul 2>&1
:done
start "" "{exe}"
del "%~f0"
""")
    flags = 0x08000000 | 0x00000008  # CREATE_NO_WINDOW | DETACHED_PROCESS
    subprocess.Popen(["cmd", "/c", script], creationflags=flags, close_fds=True)
