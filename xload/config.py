"""Paths, settings and file categories for Xload."""
import json
import os
import threading
from pathlib import Path

APP_NAME = "Xload"
from .osutil import data_dir

DATA_DIR = data_dir(APP_NAME)
DATA_DIR.mkdir(parents=True, exist_ok=True)
SETTINGS_FILE = DATA_DIR / "settings.json"
DOWNLOADS_FILE = DATA_DIR / "downloads.json"

DEFAULT_DIR = str(Path.home() / "Downloads" / "Xload")

CATEGORIES = {
    "Compressed": ["zip", "rar", "7z", "tar", "gz", "bz2", "xz", "iso", "cab", "arj", "lzh", "sit"],
    "Documents": ["pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "rtf", "csv", "epub", "odt"],
    "Music": ["mp3", "wav", "aac", "flac", "ogg", "m4a", "wma", "aif", "opus"],
    "Programs": ["exe", "msi", "msix", "appx", "apk", "bat", "dmg", "deb", "rpm"],
    "Video": ["mp4", "mkv", "avi", "mov", "wmv", "flv", "webm", "m4v", "mpg", "mpeg", "3gp", "ts"],
    "Images": ["jpg", "jpeg", "png", "gif", "bmp", "webp", "svg", "tif", "tiff", "ico", "heic"],
}

DEFAULTS = {
    "download_dir": DEFAULT_DIR,
    "use_category_folders": True,
    "connections": 8,              # segments per download
    "max_active": 3,               # simultaneous downloads in the queue
    "speed_limit_kb": 0,           # global limit, 0 = unlimited
    "retries": 10,
    "timeout": 30,
    "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/130.0 Safari/537.36 Xload/1.0",
    "proxy": "",                   # e.g. http://127.0.0.1:8080
    "monitor_clipboard": True,
    "clipboard_exts": "zip rar 7z exe msi iso mp4 mkv mp3 pdf apk avi mov",
    "browser_port": 9614,
    "browser_confirm": True,       # show the Add dialog for links sent by the browser
    "close_to_tray": True,
    "notify": True,
    "show_progress_window": True,
    "start_immediately": True,
    "show_complete_dialog": False,   # a quiet notification is shown instead
    "verify_ssl": True,
    "scheduler": {
        "enabled": False,
        "start_time": "02:00",
        "stop_time": "",
        "days": [0, 1, 2, 3, 4, 5, 6],
        "after_done": "none",       # none, exit, sleep, hibernate, shutdown
    },
}


def category_for(filename: str) -> str:
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    for cat, exts in CATEGORIES.items():
        if ext in exts:
            return cat
    return "General"


class Settings:
    def __init__(self):
        self._lock = threading.Lock()
        self.data = json.loads(json.dumps(DEFAULTS))
        if SETTINGS_FILE.exists():
            try:
                saved = json.loads(SETTINGS_FILE.read_text("utf-8"))
                sched = {**self.data["scheduler"], **saved.get("scheduler", {})}
                self.data.update(saved)
                self.data["scheduler"] = sched
            except (OSError, ValueError):
                pass

    def __getitem__(self, key):
        return self.data[key]

    def __setitem__(self, key, value):
        self.data[key] = value

    def save(self):
        with self._lock:
            tmp = SETTINGS_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, indent=2), "utf-8")
            os.replace(tmp, SETTINGS_FILE)

    def folder_for(self, filename: str) -> str:
        base = self.data["download_dir"]
        if self.data["use_category_folders"]:
            return str(Path(base) / category_for(filename))
        return base
