"""Download list, queue, scheduler and after-download actions."""
import datetime as dt
import json
import os
import queue
import subprocess
import threading
import time

from . import engine, osutil
from .config import DOWNLOADS_FILE, Settings, category_for
from .engine import COMPLETE, DOWNLOADING, ERROR, PAUSED, QUEUED, Download, SpeedLimiter


class Manager:
    def __init__(self):
        self.settings = Settings()
        self.limiter = SpeedLimiter(self.settings["speed_limit_kb"] * 1024)
        self.downloads: list[Download] = []
        self.events = queue.Queue()          # ("finished", dl) / ("add", payload) / ("exit", None)
        self.queue_running = False
        self._queue_touched = False
        self._lock = threading.RLock()
        self._save_lock = threading.Lock()
        self._last_sched_minute = None
        self._load()
        self._stop = threading.Event()
        threading.Thread(target=self._loop, daemon=True, name="manager").start()

    # ---------------------------------------------------------- persistence
    def _load(self):
        items = None
        for f in (DOWNLOADS_FILE, DOWNLOADS_FILE.with_suffix(".bak")):
            try:
                items = json.loads(f.read_text("utf-8"))
                break
            except (OSError, ValueError):
                continue                             # missing or damaged: try the backup copy
        if not items:
            return
        for d in items:
            dl = Download(d.pop("url"), d.pop("folder"), d.pop("filename"),
                          settings=self.settings, global_limiter=self.limiter, **d)
            dl.on_finish = self._finished
            self.downloads.append(dl)

    def save(self):
        with self._lock:
            data = [d.to_dict() for d in self.downloads]
        with self._save_lock:
            tmp = DOWNLOADS_FILE.with_suffix(".tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(json.dumps(data, indent=1))
                f.flush()
                os.fsync(f.fileno())                 # the list itself must survive a power cut
            if DOWNLOADS_FILE.exists():
                try:
                    os.replace(DOWNLOADS_FILE, DOWNLOADS_FILE.with_suffix(".bak"))
                except OSError:
                    pass
            os.replace(tmp, DOWNLOADS_FILE)

    # ---------------------------------------------------------------- items
    def add(self, url, folder=None, filename=None, start=True, queued=False, **opts):
        name = filename or engine.name_from_url(url)
        folder = folder or self.settings.folder_for(name)
        dl = Download(url, folder, filename, settings=self.settings, global_limiter=self.limiter, **opts)
        dl.on_finish = self._finished
        with self._lock:
            self.downloads.append(dl)
        if queued:
            dl.status = QUEUED
        elif start:
            dl.start()
        self.save()
        return dl

    def remove(self, dl, delete_file=False):
        dl.pause()
        dl.wait(5)
        with self._lock:
            if dl in self.downloads:
                self.downloads.remove(dl)
        try:
            dl.part_path.unlink()
        except OSError:
            pass
        if delete_file and dl.status == COMPLETE:
            try:
                dl.path.unlink()
            except OSError:
                pass
        self.save()

    def find(self, dl_id):
        return next((d for d in self.downloads if d.id == dl_id), None)

    def category(self, dl):
        return category_for(dl.filename)

    def active(self):
        return [d for d in self.downloads if d.running]

    def total_speed(self):
        return sum(d.speed for d in self.downloads if d.running)

    def set_speed_limit(self, kb):
        self.settings["speed_limit_kb"] = max(0, int(kb))
        self.limiter.set_rate(self.settings["speed_limit_kb"] * 1024)
        self.settings.save()

    def resume_all(self):
        for d in self.downloads:
            if d.status in (PAUSED, ERROR, engine.STOPPED):
                d.start()

    def pause_all(self):
        self.queue_running = False
        for d in self.downloads:
            if d.running:
                d.pause()
        self.save()

    # ---------------------------------------------------------------- queue
    def start_queue(self):
        self.queue_running = True
        self._queue_touched = False

    def stop_queue(self):
        self.queue_running = False
        for d in self.downloads:
            if d.running and getattr(d, "from_queue", False):
                d.pause()
                d.status = QUEUED

    def _tick_queue(self):
        if not self.queue_running:
            return
        running = [d for d in self.downloads if d.running]
        waiting = [d for d in self.downloads if d.status == QUEUED and not d.running]
        free = max(0, int(self.settings["max_active"]) - len(running))
        for d in waiting[:free]:
            d.from_queue = True
            d.start()
            self._queue_touched = True
        if self._queue_touched and not waiting and not any(
                d.running and getattr(d, "from_queue", False) for d in self.downloads):
            self.queue_running = False
            self._queue_touched = False
            self.events.put(("queue_done", None))
            self._after_done()

    def _after_done(self):
        action = self.settings["scheduler"].get("after_done", "none")
        if action in ("shutdown", "hibernate", "sleep"):
            osutil.power_action(action)
        elif action == "exit":
            self.events.put(("exit", None))

    def _tick_scheduler(self):
        sc = self.settings["scheduler"]
        if not sc.get("enabled"):
            return
        now = dt.datetime.now()
        minute = now.strftime("%H:%M")
        if minute == self._last_sched_minute:
            return
        self._last_sched_minute = minute
        if now.weekday() not in sc.get("days", []):
            return
        if minute == sc.get("start_time"):
            self.start_queue()
            self.events.put(("info", "Scheduler started the download queue."))
        elif sc.get("stop_time") and minute == sc.get("stop_time"):
            self.stop_queue()
            self.events.put(("info", "Scheduler stopped the download queue."))

    def _tick_auto_retry(self):
        """Downloads that stopped because the connection was down are tried again every minute."""
        now = time.monotonic()
        for d in self.downloads:
            if d.status == ERROR and d.retryable and not d.running:
                due = getattr(d, "_retry_at", None)
                if due is None:
                    d._retry_at = now + 60
                elif now >= due:
                    d._retry_at = None
                    d.start()

    def _finished(self, dl):
        self.events.put(("finished", dl))

    def _loop(self):
        last_save = time.monotonic()
        while not self._stop.wait(1):
            try:
                self._tick_queue()
                self._tick_scheduler()
                self._tick_auto_retry()
                if time.monotonic() - last_save > 3 and self.active():
                    self.save()
                    last_save = time.monotonic()
            except Exception:                        # noqa: BLE001
                pass

    def shutdown(self):
        self._stop.set()
        for d in self.downloads:
            if d.running:
                d.pause()
        for d in self.downloads:
            d.wait(3)
        self.save()


__all__ = ["Manager", "QUEUED", "DOWNLOADING", "PAUSED", "COMPLETE", "ERROR"]
