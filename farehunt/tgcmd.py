"""Telegram commands: control FAREHUNT from the phone while the PC runs it.

/check [name]  지금 확인 (all watches, or the ones whose name contains [name])
/status        감시 상태 (latest prices, last/next check, paused or not)
/pause /resume 일시정지 / 다시 시작
/help          명령어 목록

Korean words work too, with or without a slash: 확인, 상태, 일시정지(정지), 재개(시작), 도움말.
Only messages from the configured chat are obeyed. Long polling, so replies come within a second or two.
"""
from __future__ import annotations

import html
import threading
import time

import requests

COMMANDS = [("check", "지금 확인 (뒤에 이름 일부를 쓰면 그 감시만)"), ("status", "감시 상태"),
            ("pause", "일시정지"), ("resume", "다시 시작"), ("help", "명령어 목록")]
ALIASES = {
    "check": "check", "확인": "check", "지금확인": "check", "체크": "check",
    "status": "status", "상태": "status", "목록": "status",
    "pause": "pause", "일시정지": "pause", "정지": "pause", "멈춰": "pause",
    "resume": "resume", "재개": "resume", "시작": "resume", "다시시작": "resume",
    "help": "help", "start": "help", "도움말": "help", "도움": "help", "명령어": "help",
}
MAX_AGE = 180        # ignore commands older than this (e.g. sent while the PC was off)


def parse(text: str) -> tuple[str | None, str]:
    """'/check@MyBot 오사카' -> ('check', '오사카'). Unknown -> (None, '')."""
    t = (text or "").strip()
    if not t:
        return None, ""
    head, _, rest = t.partition(" ")
    head = head.lstrip("/").split("@")[0].strip().lower()
    cmd = ALIASES.get(head) or ALIASES.get(head.replace(" ", ""))
    if not cmd and not t.startswith("/"):
        cmd = ALIASES.get(t.replace(" ", "").lower())
        rest = ""
    return (cmd, rest.strip()) if cmd else (None, "")


def _ago(ts) -> str:
    if not ts:
        return "아직 안 함"
    m = int((time.time() - ts) // 60)
    if m < 1:
        return "방금"
    if m < 60:
        return f"{m}분 전"
    if m < 60 * 24:
        return f"{m // 60}시간 전"
    return f"{m // 1440}일 전"


def _in(sec) -> str:
    if sec <= 60:
        return "곧"
    m = int(sec // 60)
    return f"{m}분 후" if m < 60 else f"약 {m / 60:.0f}시간 후"


class TelegramCommands(threading.Thread):
    def __init__(self, settings, db, sched, engine, on_paused=None):
        super().__init__(daemon=True)
        self.s, self.db, self.sched, self.engine = settings, db, sched, engine
        self.on_paused = on_paused
        self._stop = threading.Event()
        self._menu_set_for = None

    def stop(self):
        self._stop.set()

    # ------------------------------------------------------------------ telegram plumbing
    def _creds(self):
        tok = (self.s.get("telegram_token") or "").strip()
        chat = str(self.s.get("telegram_chat_id") or "").strip()
        return (tok, chat) if tok and chat else (None, None)

    def _api(self, tok, method, **kw):
        timeout = kw.pop("_timeout", 20)
        r = requests.post(f"https://api.telegram.org/bot{tok}/{method}", json=kw, timeout=timeout)
        j = r.json()
        if not j.get("ok"):
            raise RuntimeError(j.get("description", method))
        return j.get("result")

    def reply(self, text):
        tok, chat = self._creds()
        if tok:
            self._api(tok, "sendMessage", chat_id=chat, text=text, parse_mode="HTML",
                      disable_web_page_preview=True)

    def _menu(self, tok):
        if self._menu_set_for == tok:
            return
        try:
            self._api(tok, "setMyCommands", commands=[{"command": c, "description": d} for c, d in COMMANDS])
            self._menu_set_for = tok
        except Exception:  # noqa: BLE001
            pass

    def run(self):
        time.sleep(5)
        while not self._stop.is_set():
            tok, chat = self._creds()
            if not tok:
                self._stop.wait(30)
                continue
            self._menu(tok)
            try:
                off = self.s.get("tg_cmd_offset")
                ups = self._api(tok, "getUpdates", offset=off, timeout=25,
                                allowed_updates=["message"], _timeout=40) or []
            except Exception:  # noqa: BLE001 - offline, bad token, another poller ... try again later
                self._stop.wait(20)
                continue
            for u in ups:
                self.s.set("tg_cmd_offset", u["update_id"] + 1)
                if off is None:
                    continue                      # first start: skip the backlog
                m = u.get("message") or {}
                if str((m.get("chat") or {}).get("id")) != chat:
                    continue
                if time.time() - float(m.get("date") or 0) > MAX_AGE:
                    continue
                try:
                    self.handle(m.get("text") or "")
                except Exception as e:  # noqa: BLE001
                    try:
                        self.reply(f"명령을 처리하지 못했어요: {html.escape(str(e))}")
                    except Exception:  # noqa: BLE001
                        pass
            if off is None and not ups:
                self.s.set("tg_cmd_offset", 0)

    # ------------------------------------------------------------------ commands
    def handle(self, text: str) -> str | None:
        cmd, arg = parse(text)
        if not cmd:
            return None
        out = getattr(self, f"cmd_{cmd}")(arg)
        if out:
            self.reply(out)
        return out

    def _watches(self, arg=""):
        ws = [w for w in self.s.watches() if w.get("enabled")]
        if arg:
            a = arg.replace(" ", "").lower()
            ws = [w for w in self.s.watches() if not w.get("archived") and a in w["name"].replace(" ", "").lower()]
        return ws

    def cmd_help(self, _=""):
        return ("<b>FAREHUNT 명령어</b>\n"
                "/check 지금 확인 (예: <code>/check 오사카</code>)\n"
                "/status 감시 상태\n"
                "/pause 일시정지 · /resume 다시 시작\n"
                "한글로 '확인', '상태', '정지', '재개'라고 보내도 돼요.")

    def cmd_check(self, arg=""):
        ws = self._watches(arg)
        if not ws:
            return f"'{html.escape(arg)}'와 맞는 감시가 없어요." if arg else "켜진 감시가 없어요."
        for w in ws:
            self.sched.run_now(w["id"], manual=True)
        names = ", ".join(html.escape(w["name"]) for w in ws)
        tail = " (일시정지 중이어도 이번 확인은 해요)" if self.sched.paused else ""
        return f"🔎 확인 시작: {names}{tail}\n끝나면 결과를 보낼게요."

    def cmd_status(self, _=""):
        lines = [f"<b>FAREHUNT</b> · {'⏸ 일시정지' if self.sched.paused else '🟢 감시 중'}"]
        if self.sched.running_id:
            w = next((x for x in self.s.watches() if x["id"] == self.sched.running_id), None)
            if w:
                lines.append(f"지금 확인 중: {html.escape(w['name'])}")
        for w in self.s.watches():
            if w.get("archived"):
                continue
            last = self.db.last_run(w["id"])
            b = self.db.latest_best(w["id"])
            price = f"{b['price']:,.0f}원" if b else "가격 없음"
            if not w.get("enabled"):
                lines.append(f"\n⚪ <b>{html.escape(w['name'])}</b> (꺼짐)")
                continue
            try:
                hrs = float(self.sched._interval(w))
            except Exception:  # noqa: BLE001
                hrs = float(w.get("interval_hours") or 6)
            nxt = _in((last or 0) + hrs * 3600 - time.time()) if not self.sched.paused else "일시정지 중"
            dates = ""
            if b and b["depart"]:
                dates = f" · {b['depart'][5:].replace('-', '/')}" + (f"~{b['ret'][5:].replace('-', '/')}" if b["ret"] else "")
            extra = ""
            try:
                import json as _j
                d = _j.loads(b["detail"]) if b and b.get("detail") else {}
                if d.get("deadline"):
                    extra += f"\n📆 {d['deadline']['text']}"
                if (d.get("selling") or {}).get("text"):
                    extra += f"\n⏳ {html.escape(d['selling']['text'])}"
            except Exception:  # noqa: BLE001
                pass
            lines.append(f"\n🟢 <b>{html.escape(w['name'])}</b>\n최저 {price}{dates}\n"
                         f"마지막 확인 {_ago(last)} · 다음 {nxt}{extra}")
        return "\n".join(lines)

    def cmd_pause(self, _=""):
        if self.sched.paused:
            return "이미 일시정지 중이에요. /resume 으로 다시 시작해요."
        self.sched.paused = True
        if self.on_paused:
            self.on_paused(True)
        return "⏸ 일시정지했어요. 자동 확인과 알림을 멈춰요. /resume 으로 다시 시작해요."

    def cmd_resume(self, _=""):
        if not self.sched.paused:
            return "이미 감시 중이에요."
        self.sched.paused = False
        if self.on_paused:
            self.on_paused(False)
        return "▶️ 다시 감시를 시작했어요."
