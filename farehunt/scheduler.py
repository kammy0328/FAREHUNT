"""Background loop: runs each enabled watch when it is due, plus the sale pages."""
from __future__ import annotations

import queue
import threading
import time

from .config import Settings
from .db import DB
from .engine import Engine

SALES_ID = "__sales__"
SUMMARY_ID = "__summary__"
FEEDS_ID = "__feeds__"
PATROL_ID = "__patrol__"
EXPLORE_ID = "__explore__"


class Scheduler(threading.Thread):
    def __init__(self, settings: Settings, db: DB, engine: Engine, tick: float = 30):
        super().__init__(daemon=True)
        self.s, self.db, self.engine = settings, db, engine
        self.tick = tick
        self.paused = False
        self._stop = threading.Event()
        self._manual: queue.Queue[str] = queue.Queue()
        self.running_id: str | None = None
        self.pending: list[str] = []   # queued manual checks, for the UI
        self.manual_ids: set[str] = set()  # checks the user started: also report the result on Telegram

    def run_now(self, watch_id: str, manual: bool = False):
        if manual:
            self.manual_ids.add(watch_id)
        if watch_id not in self.pending and watch_id != self.running_id:
            self.pending.append(watch_id)
            self._manual.put(watch_id)

    @property
    def busy(self) -> bool:
        return bool(self.pending) or self.running_id is not None

    def stop(self):
        self._stop.set()

    def due(self, last_ts: float | None, hours: float) -> bool:
        return last_ts is None or time.time() - last_ts >= hours * 3600

    def summary_due(self, now=None) -> bool:
        if not self.s.get("summary_enabled", True):
            return False
        now = now or time.time()
        lt = time.localtime(now)
        if lt.tm_hour < int(self.s.get("summary_hour", 9)):
            return False
        last = self.db.last_run(SUMMARY_ID)
        return last is None or time.localtime(last)[:3] != lt[:3]

    def _run(self, wid: str):
        self.running_id = wid
        if wid in self.pending:
            self.pending.remove(wid)
        try:
            if wid == SALES_ID:
                self.engine.check_sales()
                for hit in self.engine.pop_sale_hits():     # related sale notice -> check that watch now
                    self.run_now(hit)
            elif wid == FEEDS_ID:
                self.engine.check_feeds()
                self.db.log(FEEDS_ID, "ok", "커뮤니티 확인")
                for hit in self.engine.pop_patrol_hits():
                    self.run_now(hit)
            elif wid == PATROL_ID:
                msg = self.engine.patrol()
                self.db.log(PATROL_ID, "ok", msg)
                for hit in self.engine.pop_patrol_hits():
                    self.run_now(hit)
            elif wid == EXPLORE_ID:
                self.db.log(EXPLORE_ID, "ok", self.engine.explore())
            elif wid == SUMMARY_ID:
                try:
                    self.engine.daily_summary()
                except Exception as e:
                    self.db.log(SUMMARY_ID, "error", f"아침 요약 실패: {e}")
            else:
                w = next((x for x in self.s.watches() if x["id"] == wid), None)
                if w:
                    self.engine.check_watch(w)
                    if wid in self.manual_ids and self.s.get("notify_manual", True):
                        self.engine.send_check_result(w)
                self.manual_ids.discard(wid)
        finally:
            self.running_id = None

    def run(self):
        time.sleep(3)
        while not self._stop.is_set():
            try:
                while not self._manual.empty():
                    self._run(self._manual.get_nowait())
                if not self.paused:
                    for w in self.s.watches():
                        if self._stop.is_set() or not self._manual.empty():
                            break
                        if w.get("enabled") and self.due(self.db.last_run(w["id"]), self._interval(w)):
                            self._run(w["id"])
                    if self.summary_due():
                        self._run(SUMMARY_ID)
                    if time.time() - float(self.s.get("last_archive", 0)) > 6 * 3600:
                        self.s.set("last_archive", time.time())
                        self.archive_past()
                    if time.time() - float(self.s.get("last_fuel", 0)) > 86400:
                        self.s.set("last_fuel", time.time())
                        try:
                            self.db.log("__app__", "ok", self.engine.check_fuel())
                        except Exception as e:  # noqa: BLE001
                            self.db.log("__app__", "warn", f"유류할증료 확인 실패: {e}")
                    if time.time() - float(self.s.get("last_compact", 0)) > 86400:
                        self.s.set("last_compact", time.time())
                        try:
                            n = self.db.compact(90)
                            if n:
                                self.db.log("__app__", "ok", f"오래된 기록 정리: {n:,}줄")
                        except Exception as e:  # noqa: BLE001
                            self.db.log("__app__", "warn", f"기록 정리 실패: {e}")
                    if self.s.get("feeds_enabled", True) and self.due(self.db.last_run(FEEDS_ID),
                                                                     float(self.s.get("feeds_minutes", 10)) / 60):
                        self._run(FEEDS_ID)
                    if self.s.get("explore_enabled", True) and self.due(self.db.last_run(EXPLORE_ID),
                                                                       float(self.s.get("explore_hours", 24))):
                        self._run(EXPLORE_ID)
                    pm = float(self.s.get("patrol_minutes", 45))
                    try:
                        if self.engine.hot_hour_now():
                            pm = min(pm, 15)            # prices usually fall around now: patrol more often (free)
                    except Exception:  # noqa: BLE001
                        pass
                    if self.s.get("patrol_enabled", True) and self.due(self.db.last_run(PATROL_ID), pm / 60):
                        self._run(PATROL_ID)
                    if self.s.get("sale_pages") and self.due(self.db.last_run(SALES_ID),
                                                             float(self.s.get("sale_interval_hours", 3))):
                        self._run(SALES_ID)
            except Exception as e:  # never let the loop die
                self.db.log(None, "error", f"스케줄러 오류: {e}")
            self._stop.wait(self.tick)

    def archive_past(self):
        try:
            names = self.s.archive_past()
        except Exception as e:  # noqa: BLE001
            self.db.log("__app__", "warn", f"지난 감시 정리 실패: {e}")
            return []
        if names:
            msg = "출발일이 모두 지나서 '지난 감시'로 옮겼어요: " + ", ".join(names)
            self.db.log("__app__", "ok", msg)
            try:
                self.engine.on_event("archived", {"names": names})
                if self.engine.telegram_ready():
                    self.engine._send("🗂 " + msg)
            except Exception:  # noqa: BLE001
                pass
        return names

    def _interval(self, w) -> float:
        try:
            return float(self.engine.effective_interval(w))
        except Exception:  # noqa: BLE001
            return float(w["interval_hours"])
