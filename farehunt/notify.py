"""Telegram, Windows toast and browser opening."""
from __future__ import annotations

import html
import sys
import webbrowser

import requests


def telegram_send(token: str, chat_id: str, text_html: str, url: str | None = None,
                  button: str = "예약 페이지 열기", buttons: list | None = None) -> None:
    """buttons: rows of (label, url) for several link buttons; otherwise one button for url."""
    if not token or not chat_id:
        return
    payload = {"chat_id": chat_id, "text": text_html, "parse_mode": "HTML",
               "disable_web_page_preview": True}
    rows = [[({"text": t, "callback_data": u[3:]} if u.startswith("cb:") else {"text": t, "url": u})
             for t, u in row if u] for row in (buttons or [])]
    rows = [r for r in rows if r]
    if not rows and url:
        rows = [[{"text": button, "url": url}]]
    if rows:
        payload["reply_markup"] = {"inline_keyboard": rows}
    r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage", json=payload, timeout=20)
    data = r.json()
    if not data.get("ok"):
        # retry without the button (some redirect URLs are rejected by Telegram)
        if rows:
            payload.pop("reply_markup", None)
            payload["text"] = text_html + "\n\n" + "\n".join(html.escape(b["url"]) for r in rows for b in r[:1] if "url" in b)
            r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage", json=payload, timeout=20)
            data = r.json()
        if not data.get("ok"):
            raise RuntimeError(data.get("description", "텔레그램 전송 실패"))


def telegram_photo(token: str, chat_id: str, png: bytes, caption: str = "") -> None:
    if not token or not chat_id:
        return
    r = requests.post(f"https://api.telegram.org/bot{token}/sendPhoto",
                      data={"chat_id": chat_id, "caption": caption[:1000]},
                      files={"photo": ("chart.png", png, "image/png")}, timeout=30)
    data = r.json()
    if not data.get("ok"):
        raise RuntimeError(data.get("description", "텔레그램 사진 전송 실패"))


def telegram_find_chat_id(token: str) -> str | None:
    """User sends any message to the bot first; returns the latest chat id."""
    r = requests.get(f"https://api.telegram.org/bot{token}/getUpdates", timeout=20)
    data = r.json()
    if not data.get("ok"):
        raise RuntimeError(data.get("description", "봇 토큰 확인 실패"))
    for upd in reversed(data.get("result", [])):
        msg = upd.get("message") or upd.get("channel_post") or {}
        chat = msg.get("chat") or {}
        if chat.get("id") is not None:
            return str(chat["id"])
    return None


def toast(title: str, message: str, url: str | None = None, icon_path: str | None = None) -> None:
    if sys.platform != "win32":
        return
    try:
        from winotify import Notification, audio
    except ImportError:
        return
    n = Notification(app_id="FAREHUNT", title=title, msg=message[:250],
                     icon=icon_path or "", launch=url or "")
    if url:
        n.add_actions(label="예약 페이지 열기", launch=url)
    n.set_audio(audio.Default, loop=False)
    n.show()


def open_url(url: str) -> None:
    if url:
        webbrowser.open(url, new=2)


def alarm(seconds: int = 15) -> None:
    """Repeat a Windows alert sound for a few seconds (error fares)."""
    if sys.platform != "win32":
        return
    try:
        import time
        import winsound
        end = time.time() + seconds
        while time.time() < end:
            winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
            time.sleep(1.2)
    except Exception:  # noqa: BLE001
        pass


def telegram_updates(token: str, offset: int | None = None) -> list:
    r = requests.get(f"https://api.telegram.org/bot{token}/getUpdates",
                     params={"offset": offset, "timeout": 0, "allowed_updates": '["callback_query"]'}, timeout=15)
    data = r.json()
    return data.get("result", []) if data.get("ok") else []


def telegram_answer(token: str, callback_id: str, text: str) -> None:
    requests.post(f"https://api.telegram.org/bot{token}/answerCallbackQuery",
                  json={"callback_query_id": callback_id, "text": text}, timeout=15)
