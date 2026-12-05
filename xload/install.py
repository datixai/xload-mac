"""Install, uninstall and start-with-system helpers for Windows, macOS and Linux.

Windows: the packaged Xload.exe installs itself per user (no admin) into
%LOCALAPPDATA%\\Programs\\Xload with Start menu and desktop shortcuts and an
entry in Settings > Apps.
macOS: the .app is dragged into Applications; start at login uses a LaunchAgent.
Linux: install.sh or the .deb package installs it; start at login uses
~/.config/autostart.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import __version__
from .osutil import IS_LINUX, IS_MAC, IS_WIN, NO_WINDOW, data_dir

APP_ID = "DatixAI.Xload"
INSTALL_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Programs" / "Xload"
INSTALLED_EXE = INSTALL_DIR / "Xload.exe"
UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\Xload"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
MAC_AGENT = Path.home() / "Library" / "LaunchAgents" / "ai.datix.xload.plist"
LINUX_AUTOSTART = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "autostart" / "xload.desktop"


def frozen():
    return getattr(sys, "frozen", False)


def resource(*parts):
    """Path to a file shipped with the app (inside the bundle when frozen)."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base.joinpath(*parts)


def extension_dir():
    """Folder with the browser extension that the user loads in their browser."""
    if IS_WIN:
        if frozen():
            here = Path(sys.executable).parent / "extension"
            return here if here.exists() else resource("extension")
        return Path(__file__).resolve().parent.parent / "extension"
    # macOS and Linux: keep a copy in the data folder, which is easy to pick in a file dialog
    target = data_dir() / "extension"
    src = resource("extension")
    stamp = target / ".version"
    try:
        if src.exists() and (not stamp.exists() or stamp.read_text() != __version__):
            if target.exists():
                shutil.rmtree(target, ignore_errors=True)
            shutil.copytree(src, target)
            stamp.write_text(__version__)
    except OSError:
        return src
    return target


# ---------------------------------------------------------------- Windows install
def is_installed():
    return IS_WIN and INSTALLED_EXE.exists()


def running_installed():
    return IS_WIN and frozen() and Path(sys.executable).resolve() == INSTALLED_EXE.resolve()


def _shell_folder(name):
    ps = f"[Environment]::GetFolderPath('{name}')"
    out = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                         capture_output=True, text=True, creationflags=NO_WINDOW)
    return Path(out.stdout.strip())


def _shortcut(lnk: Path, target: Path, args=""):
    lnk.parent.mkdir(parents=True, exist_ok=True)
    ps = (
        "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:XL_LNK);"
        "$s.TargetPath=$env:XL_TARGET;$s.Arguments=$env:XL_ARGS;"
        "$s.WorkingDirectory=(Split-Path $env:XL_TARGET);$s.IconLocation=$env:XL_TARGET+',0';"
        "$s.Description='Xload download manager. Developed by Datix AI';$s.Save()"
    )
    env = {**os.environ, "XL_LNK": str(lnk), "XL_TARGET": str(target), "XL_ARGS": args}
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], env=env, creationflags=NO_WINDOW,
                   check=True)


def shortcut_paths():
    return [_shell_folder("Programs") / "Xload.lnk", _shell_folder("Desktop") / "Xload.lnk"]


def install(desktop=True, autostart=False):
    """Windows only: copy the running exe into the install folder and register it."""
    if not (IS_WIN and frozen()):
        raise RuntimeError("Self-install works from the packaged Windows Xload.exe only.")
    import winreg
    INSTALL_DIR.mkdir(parents=True, exist_ok=True)
    if Path(sys.executable).resolve() != INSTALLED_EXE.resolve():
        shutil.copy2(sys.executable, INSTALLED_EXE)
    ext_target = INSTALL_DIR / "extension"
    if ext_target.exists():
        shutil.rmtree(ext_target, ignore_errors=True)
    shutil.copytree(resource("extension"), ext_target)

    start_menu, desk = shortcut_paths()
    _shortcut(start_menu, INSTALLED_EXE)
    if desktop:
        _shortcut(desk, INSTALLED_EXE)

    size_kb = sum(f.stat().st_size for f in INSTALL_DIR.rglob("*") if f.is_file()) // 1024
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as k:
        for name, value in {
            "DisplayName": "Xload",
            "DisplayVersion": __version__,
            "Publisher": "Datix AI",
            "DisplayIcon": f"{INSTALLED_EXE},0",
            "InstallLocation": str(INSTALL_DIR),
            "UninstallString": f'"{INSTALLED_EXE}" --uninstall',
            "URLInfoAbout": "https://github.com/datixai/xload",
        }.items():
            winreg.SetValueEx(k, name, 0, winreg.REG_SZ, value)
        winreg.SetValueEx(k, "NoModify", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(k, "NoRepair", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(k, "EstimatedSize", 0, winreg.REG_DWORD, size_kb)
    set_autostart(autostart)
    return INSTALLED_EXE


def uninstall(remove_data=False):
    """Windows only: remove shortcuts and registry entries, then the install folder after exit."""
    import winreg
    for lnk in shortcut_paths():
        try:
            lnk.unlink()
        except OSError:
            pass
    set_autostart(False)
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY)
    except OSError:
        pass
    targets = [str(INSTALL_DIR)]
    if remove_data:
        targets.append(str(data_dir()))
    rm = " & ".join(f'rmdir /s /q "{t}"' for t in targets)
    subprocess.Popen(f'cmd /c ping 127.0.0.1 -n 3 >nul & {rm}', shell=True, creationflags=NO_WINDOW,
                     cwd=os.environ.get("TEMP", "C:\\"))


# ------------------------------------------------------------ start with system
def _launch_command():
    """How to start this copy of Xload."""
    if frozen():
        exe = Path(sys.executable)
        if IS_MAC and ".app/Contents/MacOS" in str(exe):
            return ["open", "-a", str(exe.parents[2])]
        return [str(INSTALLED_EXE if IS_WIN and INSTALLED_EXE.exists() else exe)]
    return [sys.executable, "-m", "xload"]


def can_autostart():
    return frozen() or not IS_WIN


def set_autostart(on: bool):
    if IS_WIN:
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            if on:
                cmd = " ".join(f'"{c}"' for c in _launch_command()) + " --tray"
                winreg.SetValueEx(k, "Xload", 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(k, "Xload")
                except FileNotFoundError:
                    pass
    elif IS_MAC:
        if on:
            MAC_AGENT.parent.mkdir(parents=True, exist_ok=True)
            args = "".join(f"<string>{c}</string>" for c in _launch_command())
            MAC_AGENT.write_text(
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
                '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
                '<plist version="1.0"><dict><key>Label</key><string>ai.datix.xload</string>'
                f'<key>ProgramArguments</key><array>{args}</array>'
                '<key>RunAtLoad</key><true/></dict></plist>\n')
        elif MAC_AGENT.exists():
            MAC_AGENT.unlink()
    elif IS_LINUX:
        if on:
            LINUX_AUTOSTART.parent.mkdir(parents=True, exist_ok=True)
            cmd = " ".join(f'"{c}"' for c in _launch_command()) + " --tray"
            LINUX_AUTOSTART.write_text(
                "[Desktop Entry]\nType=Application\nName=Xload\n"
                f"Exec={cmd}\nIcon=xload\nX-GNOME-Autostart-enabled=true\n"
                "Comment=Xload download manager. Developed by Datix AI\n")
        elif LINUX_AUTOSTART.exists():
            LINUX_AUTOSTART.unlink()


def autostart_enabled():
    if IS_WIN:
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
                winreg.QueryValueEx(k, "Xload")
                return True
        except OSError:
            return False
    if IS_MAC:
        return MAC_AGENT.exists()
    return LINUX_AUTOSTART.exists()


__all__ = ["json"]
