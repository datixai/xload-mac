"""Small helpers that differ between Windows, macOS and Linux."""
import os
import shutil
import subprocess
import sys

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _run(cmd):
    try:
        subprocess.Popen(cmd, creationflags=NO_WINDOW)
        return True
    except OSError:
        return False


def open_path(path):
    """Open a file or folder with the default app."""
    if IS_WIN:
        os.startfile(path)                           # noqa: S606
    elif IS_MAC:
        _run(["open", path])
    else:
        _run(["xdg-open", path])


def show_in_folder(path):
    """Open the folder that holds path, with the file selected where the OS allows it."""
    path = os.path.normpath(path)
    if not os.path.exists(path):
        return open_path(os.path.dirname(path))
    if IS_WIN:
        _run(["explorer", "/select,", path])
    elif IS_MAC:
        _run(["open", "-R", path])
    else:
        # most Linux file managers support the FileManager1 D-Bus call; fall back to the folder
        uri = "file://" + path
        if shutil.which("dbus-send") and _run([
                "dbus-send", "--session", "--dest=org.freedesktop.FileManager1", "--type=method_call",
                "/org/freedesktop/FileManager1", "org.freedesktop.FileManager1.ShowItems",
                f"array:string:{uri}", "string:"]):
            return
        open_path(os.path.dirname(path))


def data_dir(app_name="Xload"):
    from pathlib import Path
    if IS_WIN:
        return Path(os.environ.get("APPDATA", Path.home())) / app_name
    if IS_MAC:
        return Path.home() / "Library" / "Application Support" / app_name
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / app_name.lower()


def power_action(action):
    """Run the 'when the queue is done' action: shutdown, sleep or hibernate."""
    cmds = {
        "win32": {"shutdown": ["shutdown", "/s", "/t", "60", "/c", "Xload finished its queue."],
                  "hibernate": ["shutdown", "/h"],
                  "sleep": ["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"]},
        "darwin": {"shutdown": ["osascript", "-e", 'tell application "System Events" to shut down'],
                   "sleep": ["pmset", "sleepnow"],
                   "hibernate": ["pmset", "sleepnow"]},
        "linux": {"shutdown": ["systemctl", "poweroff"],
                  "sleep": ["systemctl", "suspend"],
                  "hibernate": ["systemctl", "hibernate"]},
    }
    key = "win32" if IS_WIN else ("darwin" if IS_MAC else "linux")
    cmd = cmds[key].get(action)
    if cmd:
        _run(cmd)


BROWSERS = {
    # label: (windows exe, mac app name, linux commands, extensions page)
    "Chrome": ("chrome", "Google Chrome", ["google-chrome", "google-chrome-stable", "chromium",
                                           "chromium-browser"], "chrome://extensions"),
    "Edge": ("msedge", "Microsoft Edge", ["microsoft-edge", "microsoft-edge-stable"], "edge://extensions"),
    "Firefox": ("firefox", "Firefox", ["firefox"], "about:debugging#/runtime/this-firefox"),
}


def open_extensions_page(label):
    exe, mac_app, linux_cmds, page = BROWSERS[label]
    if IS_WIN:
        return _run(["cmd", "/c", "start", "", exe, page])
    if IS_MAC:
        return _run(["open", "-a", mac_app, page])
    for c in linux_cmds:
        if shutil.which(c):
            return _run([c, page])
    return False
