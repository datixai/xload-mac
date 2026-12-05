"""Xload desktop window (tkinter, no extra GUI libraries needed)."""
import ctypes
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
import webbrowser
from tkinter import filedialog, messagebox, ttk
from urllib.parse import urljoin

import requests

from . import __version__, CREDIT, REPO_URL, WEBSITE
from . import install as installer
from . import osutil
from .config import CATEGORIES, Settings
from .engine import (COMPLETE, DOWNLOADING, ERROR, PAUSED, QUEUED, STOPPED, VERIFYING, Download,
                     human_size, human_time, name_from_url)
from .manager import Manager
from .server import start_server

URL_RE = re.compile(r"^https?://\S+$", re.I)
STATUS_FILTERS = ["All downloads", "Unfinished", "Finished", "Queued"]


def enable_dpi():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:                                # noqa: BLE001
        pass


def open_path(path):
    try:
        osutil.open_path(path)
    except OSError as e:
        messagebox.showerror("Xload", str(e))


def show_in_folder(path):
    osutil.show_in_folder(path)


def credit_link(parent, **style):
    """'Developed by Datix AI' that opens the Datix AI website when clicked."""
    lbl = ttk.Label(parent, text=CREDIT, cursor="hand2", **({"foreground": "#2b6cb0"} | style))
    lbl.bind("<Button-1>", lambda _e: webbrowser.open(WEBSITE))
    return lbl


def set_app_icon(win):
    """Window and taskbar icon on every OS."""
    try:
        if osutil.IS_WIN:
            win.iconbitmap(default=str(installer.resource("assets", "xload.ico")))
        else:
            img = tk.PhotoImage(file=str(installer.resource("assets", "xload.png")))
            win.iconphoto(True, img)
            win._xload_icon = img                    # keep a reference
    except tk.TclError:
        pass


def expand_batch(pattern):
    """file[001-120].jpg -> file001.jpg ... file120.jpg ; img[a-f].png -> imga.png ... imgf.png"""
    m = re.search(r"\[([0-9a-zA-Z]+)-([0-9a-zA-Z]+)\]", pattern)
    if not m:
        return [pattern]
    a, b = m.group(1), m.group(2)
    if a.isdigit() and b.isdigit():
        width = len(a) if a.startswith("0") else 0
        vals = [str(i).zfill(width) for i in range(int(a), int(b) + 1)]
    elif len(a) == 1 and len(b) == 1:
        vals = [chr(c) for c in range(ord(a), ord(b) + 1)]
    else:
        return [pattern]
    out = []
    for v in vals[:5000]:
        out.extend(expand_batch(pattern[: m.start()] + v + pattern[m.end():]))
    return out


# ====================================================================== dialogs
class AddDialog(tk.Toplevel):
    def __init__(self, app, url="", referer="", cookies="", filename=""):
        super().__init__(app.root)
        self.app, self.mgr = app, app.mgr
        self.title("Add download")
        self.transient(app.root)
        self.resizable(True, False)
        st = self.mgr.settings
        pad = {"padx": 6, "pady": 3}
        f = ttk.Frame(self, padding=10)
        f.pack(fill="both", expand=True)
        f.columnconfigure(1, weight=1)

        self.v_url = tk.StringVar(value=url)
        self.v_name = tk.StringVar(value=filename or (name_from_url(url) if url else ""))
        self.v_folder = tk.StringVar(value=st.folder_for(self.v_name.get() or "x"))
        self.v_conn = tk.IntVar(value=st["connections"])
        self.v_ref = tk.StringVar(value=referer)
        self.v_cookie = tk.StringVar(value=cookies)
        self.v_user = tk.StringVar()
        self.v_pass = tk.StringVar()
        self.v_sum = tk.StringVar()
        self.v_desc = tk.StringVar()
        self.v_info = tk.StringVar(value="")
        self._name_edited = bool(filename)

        rows = [("Address (URL)", self.v_url), ("Save as", self.v_name)]
        for r, (lbl, var) in enumerate(rows):
            ttk.Label(f, text=lbl).grid(row=r, column=0, sticky="w", **pad)
            e = ttk.Entry(f, textvariable=var, width=70)
            e.grid(row=r, column=1, columnspan=2, sticky="ew", **pad)
            if r == 0:
                e.focus_set()
                e.bind("<FocusOut>", lambda _e: self.probe())
            else:
                e.bind("<Key>", lambda _e: setattr(self, "_name_edited", True))
        ttk.Label(f, text="Folder").grid(row=2, column=0, sticky="w", **pad)
        ttk.Entry(f, textvariable=self.v_folder).grid(row=2, column=1, sticky="ew", **pad)
        ttk.Button(f, text="Browse", command=self.browse).grid(row=2, column=2, **pad)
        ttk.Label(f, textvariable=self.v_info, foreground="#2b6cb0").grid(
            row=3, column=1, columnspan=2, sticky="w", **pad)

        adv = ttk.LabelFrame(f, text="Advanced", padding=6)
        adv.grid(row=4, column=0, columnspan=3, sticky="ew", pady=6)
        adv.columnconfigure(1, weight=1)
        adv.columnconfigure(3, weight=1)
        ttk.Label(adv, text="Connections").grid(row=0, column=0, sticky="w", **pad)
        ttk.Spinbox(adv, from_=1, to=32, textvariable=self.v_conn, width=6).grid(
            row=0, column=1, sticky="w", **pad)
        ttk.Label(adv, text="Checksum").grid(row=0, column=2, sticky="w", **pad)
        ttk.Entry(adv, textvariable=self.v_sum).grid(row=0, column=3, sticky="ew", **pad)
        ttk.Label(adv, text="Referer").grid(row=1, column=0, sticky="w", **pad)
        ttk.Entry(adv, textvariable=self.v_ref).grid(row=1, column=1, columnspan=3, sticky="ew", **pad)
        ttk.Label(adv, text="Cookies").grid(row=2, column=0, sticky="w", **pad)
        ttk.Entry(adv, textvariable=self.v_cookie).grid(row=2, column=1, columnspan=3, sticky="ew", **pad)
        ttk.Label(adv, text="Login user").grid(row=3, column=0, sticky="w", **pad)
        ttk.Entry(adv, textvariable=self.v_user).grid(row=3, column=1, sticky="ew", **pad)
        ttk.Label(adv, text="Password").grid(row=3, column=2, sticky="w", **pad)
        ttk.Entry(adv, textvariable=self.v_pass, show="*").grid(row=3, column=3, sticky="ew", **pad)
        ttk.Label(adv, text="Description").grid(row=4, column=0, sticky="w", **pad)
        ttk.Entry(adv, textvariable=self.v_desc).grid(row=4, column=1, columnspan=3, sticky="ew", **pad)
        ttk.Label(adv, text="Checksum format: sha256:<hash> or md5:<hash>", foreground="#666").grid(
            row=5, column=1, columnspan=3, sticky="w", **pad)

        b = ttk.Frame(f)
        b.grid(row=5, column=0, columnspan=3, sticky="e", pady=(6, 0))
        ttk.Button(b, text="Start download", command=lambda: self.ok(start=True)).pack(side="left", padx=4)
        ttk.Button(b, text="Download later", command=lambda: self.ok(start=False)).pack(side="left", padx=4)
        ttk.Button(b, text="Cancel", command=self.destroy).pack(side="left", padx=4)
        self.bind("<Return>", lambda _e: self.ok(start=True))
        self.bind("<Escape>", lambda _e: self.destroy())
        if url:
            self.probe()
        self.lift()
        self.focus_force()

    def browse(self):
        d = filedialog.askdirectory(parent=self, initialdir=self.v_folder.get())
        if d:
            self.v_folder.set(d)

    def probe(self):
        url = self.v_url.get().strip()
        if not URL_RE.match(url):
            return
        self.v_info.set("Getting file information...")

        def work():
            dl = Download(url, ".", settings=self.mgr.settings,
                          referer=self.v_ref.get(), cookies=self.v_cookie.get())
            try:
                dl.probe()
                info = f"Size: {human_size(dl.size)}   Resume: {'yes' if dl.resumable else 'no'}"
                name = dl.filename
            except Exception as e:                   # noqa: BLE001
                info, name = f"Could not read file info: {e}", None

            def done():
                if not self.winfo_exists():
                    return
                self.v_info.set(info)
                if name and not self._name_edited:
                    self.v_name.set(name)
                    self.v_folder.set(self.mgr.settings.folder_for(name))
            self.after(0, done)
        threading.Thread(target=work, daemon=True).start()

    def ok(self, start):
        url = self.v_url.get().strip()
        if not URL_RE.match(url):
            messagebox.showwarning("Xload", "Please enter a valid http or https address.", parent=self)
            return
        name = self.v_name.get().strip() or None
        self.mgr.add(url, folder=self.v_folder.get().strip() or None,
                     filename=name if self._name_edited else None,
                     start=start, queued=not start, connections=int(self.v_conn.get() or 8),
                     referer=self.v_ref.get().strip(), cookies=self.v_cookie.get().strip(),
                     user=self.v_user.get(), password=self.v_pass.get(),
                     checksum=self.v_sum.get().strip(), description=self.v_desc.get().strip())
        self.app.refresh(force=True)
        self.destroy()


class BatchDialog(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app.root)
        self.app = app
        self.title("Batch download")
        self.transient(app.root)
        f = ttk.Frame(self, padding=10)
        f.pack(fill="both", expand=True)
        ttk.Label(f, text="Paste links (one per line), or a pattern such as "
                          "https://site.com/photo[001-150].jpg or file[a-z].zip").pack(anchor="w")
        self.text = tk.Text(f, width=90, height=14)
        self.text.pack(fill="both", expand=True, pady=6)
        self.v_start = tk.BooleanVar(value=False)
        ttk.Checkbutton(f, text="Start the queue now", variable=self.v_start).pack(anchor="w")
        b = ttk.Frame(f)
        b.pack(anchor="e", pady=(6, 0))
        ttk.Button(b, text="Add to queue", command=self.ok).pack(side="left", padx=4)
        ttk.Button(b, text="Cancel", command=self.destroy).pack(side="left")

    def ok(self):
        urls = []
        for line in self.text.get("1.0", "end").splitlines():
            line = line.strip()
            if URL_RE.match(line):
                urls.extend(expand_batch(line))
        if not urls:
            messagebox.showwarning("Xload", "No valid links found.", parent=self)
            return
        for u in urls:
            self.app.mgr.add(u, start=False, queued=True)
        if self.v_start.get():
            self.app.mgr.start_queue()
        self.app.refresh(force=True)
        messagebox.showinfo("Xload", f"Added {len(urls)} downloads to the queue.", parent=self)
        self.destroy()


class GrabberDialog(tk.Toplevel):
    """Site grabber: read a web page and list every downloadable link on it."""

    def __init__(self, app):
        super().__init__(app.root)
        self.app = app
        self.title("Grab links from a page")
        self.transient(app.root)
        f = ttk.Frame(self, padding=10)
        f.pack(fill="both", expand=True)
        top = ttk.Frame(f)
        top.pack(fill="x")
        self.v_url = tk.StringVar()
        self.v_ext = tk.StringVar(value=app.mgr.settings["clipboard_exts"])
        ttk.Label(top, text="Page URL").grid(row=0, column=0, sticky="w")
        ttk.Entry(top, textvariable=self.v_url, width=70).grid(row=0, column=1, sticky="ew", padx=4)
        ttk.Button(top, text="Scan", command=self.scan).grid(row=0, column=2)
        ttk.Label(top, text="File types").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(top, textvariable=self.v_ext).grid(row=1, column=1, sticky="ew", padx=4)
        top.columnconfigure(1, weight=1)
        self.lb = tk.Listbox(f, selectmode="extended", width=100, height=18)
        self.lb.pack(fill="both", expand=True, pady=6)
        self.v_info = tk.StringVar(value="Enter a page address and press Scan.")
        ttk.Label(f, textvariable=self.v_info).pack(anchor="w")
        b = ttk.Frame(f)
        b.pack(anchor="e", pady=(6, 0))
        ttk.Button(b, text="Select all", command=lambda: self.lb.select_set(0, "end")).pack(side="left", padx=4)
        ttk.Button(b, text="Add selected to queue", command=self.ok).pack(side="left", padx=4)
        ttk.Button(b, text="Close", command=self.destroy).pack(side="left")

    def scan(self):
        page = self.v_url.get().strip()
        if not URL_RE.match(page):
            return
        exts = {e.lower().lstrip(".") for e in self.v_ext.get().split()}
        self.v_info.set("Scanning...")

        def work():
            try:
                html = requests.get(page, timeout=30, headers={
                    "User-Agent": self.app.mgr.settings["user_agent"]}).text
                links = set()
                for m in re.finditer(r'(?:href|src)\s*=\s*["\']([^"\'#]+)', html, re.I):
                    u = urljoin(page, m.group(1))
                    ext = u.split("?")[0].rsplit(".", 1)[-1].lower()
                    if u.startswith("http") and (not exts or ext in exts):
                        links.add(u)
                res, msg = sorted(links), f"Found {len(links)} links."
            except Exception as e:                   # noqa: BLE001
                res, msg = [], f"Error: {e}"

            def done():
                if self.winfo_exists():
                    self.lb.delete(0, "end")
                    for u in res:
                        self.lb.insert("end", u)
                    self.v_info.set(msg)
            self.after(0, done)
        threading.Thread(target=work, daemon=True).start()

    def ok(self):
        sel = [self.lb.get(i) for i in self.lb.curselection()]
        for u in sel:
            self.app.mgr.add(u, start=False, queued=True, referer=self.v_url.get().strip())
        self.app.refresh(force=True)
        self.v_info.set(f"Added {len(sel)} links to the queue.")


SEG_COLORS = ["#2563eb", "#16a34a", "#d97706", "#9333ea", "#dc2626", "#0891b2", "#4f46e5", "#65a30d",
              "#c2410c", "#be185d", "#0d9488", "#7c3aed"]


class ProgressDialog(tk.Toplevel):
    """Live window for one download: totals, speed, time left and every connection's part."""

    def __init__(self, app, dl):
        super().__init__(app.root)
        self.app, self.dl = app, dl
        self.geometry("780x720")
        self.minsize(640, 560)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self._seg_speed = {}                         # id(seg) -> [last_pos, last_time, speed]
        f = ttk.Frame(self, padding=12)
        f.pack(fill="both", expand=True)
        f.columnconfigure(1, weight=1)
        f.columnconfigure(3, weight=1)

        self.v_name = tk.StringVar()
        ttk.Label(f, textvariable=self.v_name, font=("Segoe UI", 12, "bold")).grid(
            row=0, column=0, columnspan=4, sticky="w")
        self.v_url = tk.StringVar(value=dl.url)
        ttk.Entry(f, textvariable=self.v_url).grid(row=1, column=0, columnspan=3, sticky="ew", pady=(4, 8))
        ttk.Button(f, text="Update link", command=self.update_url).grid(row=1, column=3, sticky="e", pady=(4, 8))

        self.vars = {}
        stats = [("Status", 0, 0), ("File size", 0, 2), ("Downloaded", 1, 0), ("Transfer rate", 1, 2),
                 ("Time left", 2, 0), ("Resume support", 2, 2), ("Connections", 3, 0), ("Elapsed", 3, 2)]
        for label, r, c in stats:
            ttk.Label(f, text=label, foreground="#64748b").grid(row=2 + r, column=c, sticky="w", padx=(0, 8))
            v = tk.StringVar()
            ttk.Label(f, textvariable=v, font=("Segoe UI", 10, "bold")).grid(row=2 + r, column=c + 1, sticky="w")
            self.vars[label] = v

        self.bar = ttk.Progressbar(f, maximum=1000)
        self.bar.grid(row=6, column=0, columnspan=4, sticky="ew", pady=(12, 2))
        self.v_pct = tk.StringVar()
        ttk.Label(f, textvariable=self.v_pct, font=("Segoe UI", 18, "bold"), foreground="#1e3a8a").grid(
            row=7, column=0, columnspan=2, sticky="w")
        ttk.Label(f, text="One colour per connection", foreground="#64748b").grid(
            row=7, column=2, columnspan=2, sticky="e")
        self.canvas = tk.Canvas(f, height=26, bg="#e2e8f0", highlightthickness=1, highlightbackground="#cbd5e1")
        self.canvas.grid(row=8, column=0, columnspan=4, sticky="ew", pady=(2, 10))

        self.table = ttk.Treeview(f, columns=("n", "range", "got", "size", "speed", "state"),
                                  show="headings", height=10)
        for key, text, w, anchor in [("n", "#", 40, "center"), ("range", "Starts at", 100, "e"),
                                     ("got", "Downloaded", 110, "e"), ("size", "Part size", 100, "e"),
                                     ("speed", "Speed", 100, "e"), ("state", "Status", 200, "w")]:
            self.table.heading(key, text=text)
            self.table.column(key, width=w, anchor=anchor, stretch=key == "state")
        self.table.grid(row=9, column=0, columnspan=4, sticky="nsew")
        f.rowconfigure(9, weight=1)

        bottom = ttk.Frame(f)
        bottom.grid(row=10, column=0, columnspan=4, sticky="ew", pady=(10, 0))
        ttk.Label(bottom, text="Speed limit KB/s").pack(side="left")
        self.v_lim = tk.IntVar(value=dl.limit_kb)
        ttk.Spinbox(bottom, from_=0, to=1000000, increment=50, textvariable=self.v_lim, width=8,
                    command=self.set_limit).pack(side="left", padx=4)
        ttk.Button(bottom, text="Apply", command=self.set_limit).pack(side="left")
        self.btn_close = ttk.Button(bottom, text="Hide", command=self.close)
        self.btn_close.pack(side="right", padx=3)
        self.btn_folder = ttk.Button(bottom, text="Open folder",
                                     command=lambda: show_in_folder(str(self.dl.path)))
        self.btn_folder.pack(side="right", padx=3)
        self.btn_open = ttk.Button(bottom, text="Open file", command=lambda: open_path(str(self.dl.path)))
        self.btn = ttk.Button(bottom, text="Pause", command=self.toggle)
        self.btn.pack(side="right", padx=3)
        app.dialogs[dl.id] = self
        self.tick()

    def close(self):
        self.app.dialogs.pop(self.dl.id, None)
        self.destroy()

    def set_limit(self):
        try:
            self.dl.set_limit_kb(int(self.v_lim.get()))
            self.app.mgr.save()
        except (ValueError, tk.TclError):
            pass

    def update_url(self):
        """Replace an expired link without losing progress."""
        url = self.v_url.get().strip()
        if URL_RE.match(url) and url != self.dl.url:
            running = self.dl.running
            self.dl.pause()
            self.dl.wait(5)
            self.dl.url = url
            self.app.mgr.save()
            if running:
                self.dl.start()
            messagebox.showinfo("Xload", "Link updated. Progress was kept.", parent=self)

    def toggle(self):
        if self.dl.running:
            self.dl.pause()
            self.app.mgr.save()
        else:
            self.dl.start()

    def tick(self):
        if not self.winfo_exists():
            return
        d = self.dl
        now = time.monotonic()
        pct = d.progress
        self.title(f"{pct:.0f}%  {d.filename}")
        self.v_name.set(d.filename)
        self.vars["Status"].set(f"Checking file {d.verify_progress:.0f}%" if d.status == VERIFYING
                                else d.status + (f": {d.error}" if d.error else ""))
        self.vars["File size"].set(human_size(d.size))
        self.vars["Downloaded"].set(f"{human_size(d.downloaded if d.status != COMPLETE else d.size)}"
                                    + (f"  of  {human_size(d.size)}" if d.size > 0 else ""))
        self.vars["Transfer rate"].set(f"{human_size(d.speed)}/s" if d.running else "")
        self.vars["Time left"].set(human_time(d.eta) if d.running else ("Done" if d.status == COMPLETE else ""))
        self.vars["Resume support"].set("Yes" if d.resumable else ("No" if d.size >= 0 else "Checking..."))
        segs = sorted(list(d.segments), key=lambda s: s.start)
        active = sum(1 for s in segs if s.active)
        self.vars["Connections"].set(f"{active} working, {len(segs)} parts")
        if d.running and not hasattr(self, "_t0"):
            self._t0 = now
        if hasattr(self, "_t0"):
            self.vars["Elapsed"].set(human_time(now - self._t0) or "0s")
        self.bar["value"] = pct * 10
        self.v_pct.set(f"{pct:.1f}%")

        # colour map: each connection's part, filled as it downloads
        c = self.canvas
        c.delete("all")
        w = max(c.winfo_width(), 10)
        if d.status == COMPLETE:
            c.create_rectangle(0, 0, w, 28, fill="#16a34a", width=0)
        elif d.size > 0:
            for i, s in enumerate(segs):
                color = SEG_COLORS[(s.conn_no - 1 if s.conn_no else i) % len(SEG_COLORS)]
                x0, x1 = s.start / d.size * w, (s.pos) / d.size * w
                c.create_rectangle(x0, 0, x1, 28, fill=color, width=0)
                c.create_line(x0, 0, x0, 28, fill="#ffffff")

        # connections table
        rows = []
        for i, s in enumerate(segs):
            st = self._seg_speed.setdefault(id(s), [s.pos, now, 0.0])
            dt = now - st[1]
            if dt >= 0.5:
                inst = (s.pos - st[0]) / dt
                st[2] = inst if st[2] == 0 else st[2] * 0.6 + inst * 0.4
                st[0], st[1] = s.pos, now
            size = (s.end - s.start + 1) if s.end is not None else None
            state = s.state if (s.active or s.done or s.state not in ("Receiving data...", "Connecting...")) else "Waiting"
            if s.done:
                state = "Complete"
            rows.append((str(s.conn_no or i + 1) if s.active else "-", human_size(s.start),
                         human_size(s.pos - s.start), human_size(size) if size is not None else "Unknown",
                         f"{human_size(st[2])}/s" if s.active and st[2] > 0 else "", state))
        kids = self.table.get_children()
        if len(kids) != len(rows):
            self.table.delete(*kids)
            kids = [self.table.insert("", "end") for _ in rows]
        for k, r in zip(kids, rows):
            self.table.item(k, values=r)

        done = d.status == COMPLETE
        self.btn.config(text="Pause" if d.running else "Resume", state="disabled" if done else "normal")
        if done and not self.btn_open.winfo_ismapped():
            self.btn.pack_forget()
            self.btn_open.pack(side="right", padx=3)
            self.btn_close.config(text="Close")
        self.after(250, self.tick)


class OptionsDialog(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app.root)
        self.app = app
        self.st = st = app.mgr.settings
        self.title("Options")
        self.transient(app.root)
        nb = ttk.Notebook(self, padding=8)
        nb.pack(fill="both", expand=True)
        pad = {"padx": 6, "pady": 4}

        g = ttk.Frame(nb, padding=8)
        nb.add(g, text="General")
        g.columnconfigure(1, weight=1)
        self.v_dir = tk.StringVar(value=st["download_dir"])
        ttk.Label(g, text="Download folder").grid(row=0, column=0, sticky="w", **pad)
        ttk.Entry(g, textvariable=self.v_dir, width=50).grid(row=0, column=1, sticky="ew", **pad)
        ttk.Button(g, text="Browse", command=self.browse).grid(row=0, column=2, **pad)
        self.v_cat = tk.BooleanVar(value=st["use_category_folders"])
        ttk.Checkbutton(g, text="Sort files into category folders (Video, Music, Programs...)",
                        variable=self.v_cat).grid(row=1, column=0, columnspan=3, sticky="w", **pad)
        self.v_clip = tk.BooleanVar(value=st["monitor_clipboard"])
        ttk.Checkbutton(g, text="Watch the clipboard for download links",
                        variable=self.v_clip).grid(row=2, column=0, columnspan=3, sticky="w", **pad)
        self.v_exts = tk.StringVar(value=st["clipboard_exts"])
        ttk.Label(g, text="File types to catch").grid(row=3, column=0, sticky="w", **pad)
        ttk.Entry(g, textvariable=self.v_exts).grid(row=3, column=1, columnspan=2, sticky="ew", **pad)
        self.v_done = tk.BooleanVar(value=st["show_complete_dialog"])
        ttk.Checkbutton(g, text="Show a message when a download finishes",
                        variable=self.v_done).grid(row=4, column=0, columnspan=3, sticky="w", **pad)
        self.v_tray = tk.BooleanVar(value=st["close_to_tray"])
        ttk.Checkbutton(g, text="Close button keeps Xload running in the tray",
                        variable=self.v_tray).grid(row=5, column=0, columnspan=3, sticky="w", **pad)
        self.v_prog = tk.BooleanVar(value=st["show_progress_window"])
        ttk.Checkbutton(g, text="Open the progress window when a download starts",
                        variable=self.v_prog).grid(row=8, column=0, columnspan=3, sticky="w", **pad)
        self.v_notify = tk.BooleanVar(value=st["notify"])
        ttk.Checkbutton(g, text="Show Windows notifications",
                        variable=self.v_notify).grid(row=6, column=0, columnspan=3, sticky="w", **pad)
        self.v_auto = tk.BooleanVar(value=installer.autostart_enabled())
        cb = ttk.Checkbutton(g, text="Start Xload with Windows (in the tray)", variable=self.v_auto)
        cb.grid(row=7, column=0, columnspan=3, sticky="w", **pad)
        if not installer.can_autostart():
            cb.state(["disabled"])

        c = ttk.Frame(nb, padding=8)
        nb.add(c, text="Connection")
        c.columnconfigure(1, weight=1)
        self.v_conn = tk.IntVar(value=st["connections"])
        self.v_act = tk.IntVar(value=st["max_active"])
        self.v_lim = tk.IntVar(value=st["speed_limit_kb"])
        self.v_ret = tk.IntVar(value=st["retries"])
        self.v_to = tk.IntVar(value=st["timeout"])
        self.v_proxy = tk.StringVar(value=st["proxy"])
        self.v_ua = tk.StringVar(value=st["user_agent"])
        self.v_ssl = tk.BooleanVar(value=st["verify_ssl"])
        rows = [("Connections per download (1-32)", ttk.Spinbox(c, from_=1, to=32, textvariable=self.v_conn, width=8)),
                ("Downloads at the same time in the queue", ttk.Spinbox(c, from_=1, to=20, textvariable=self.v_act, width=8)),
                ("Total speed limit KB/s (0 = none)", ttk.Spinbox(c, from_=0, to=1000000, increment=50, textvariable=self.v_lim, width=8)),
                ("Retries when the connection drops", ttk.Spinbox(c, from_=0, to=999, textvariable=self.v_ret, width=8)),
                ("Timeout (seconds)", ttk.Spinbox(c, from_=5, to=300, textvariable=self.v_to, width=8)),
                ("Proxy (http://host:port)", ttk.Entry(c, textvariable=self.v_proxy)),
                ("User agent", ttk.Entry(c, textvariable=self.v_ua, width=50))]
        for i, (lbl, w) in enumerate(rows):
            ttk.Label(c, text=lbl).grid(row=i, column=0, sticky="w", **pad)
            w.grid(row=i, column=1, sticky="ew" if isinstance(w, ttk.Entry) else "w", **pad)
        ttk.Checkbutton(c, text="Check HTTPS certificates (recommended)", variable=self.v_ssl).grid(
            row=len(rows), column=0, columnspan=2, sticky="w", **pad)
        ttk.Label(c, text="Tip: on a slow line, 8 to 16 connections usually give the best speed.",
                  foreground="#666").grid(row=len(rows) + 1, column=0, columnspan=2, sticky="w", **pad)

        br = ttk.Frame(nb, padding=8)
        nb.add(br, text="Browser")
        self.v_port = tk.IntVar(value=st["browser_port"])
        ttk.Label(br, text="Local port for the browser extension").grid(row=0, column=0, sticky="w", **pad)
        ttk.Spinbox(br, from_=1024, to=65000, textvariable=self.v_port, width=8).grid(row=0, column=1, sticky="w", **pad)
        ttk.Label(br, justify="left", text=(
            "Chrome, Edge, Brave, Opera, Vivaldi:\n"
            "1. Open the extensions page (buttons below)\n"
            "2. Turn on Developer mode\n"
            "3. Click 'Load unpacked' and choose the Xload extension folder\n\n"
            "Firefox: open about:debugging, This Firefox, Load Temporary Add-on,\n"
            "and pick manifest.json in the extension folder.\n\n"
            "Then right-click any link and pick 'Download with Xload', or let the\n"
            "extension take over normal browser downloads automatically.")).grid(
            row=1, column=0, columnspan=2, sticky="w", **pad)
        self.v_confirm = tk.BooleanVar(value=st["browser_confirm"])
        ttk.Checkbutton(br, text="Ask before starting links sent from the browser",
                        variable=self.v_confirm).grid(row=2, column=0, columnspan=2, sticky="w", **pad)
        bb = ttk.Frame(br)
        bb.grid(row=3, column=0, columnspan=2, sticky="w", **pad)
        ttk.Button(bb, text="Open extension folder", command=self.open_ext).pack(side="left", padx=(0, 4))
        ttk.Button(bb, text="Copy folder path", command=self.copy_ext).pack(side="left", padx=4)
        for label in osutil.BROWSERS:
            ttk.Button(bb, text=label, command=lambda l=label: self.open_browser(l)).pack(side="left", padx=4)

        b = ttk.Frame(self, padding=8)
        b.pack(anchor="e")
        ttk.Button(b, text="Save", command=self.save).pack(side="left", padx=4)
        ttk.Button(b, text="Cancel", command=self.destroy).pack(side="left")

    def open_ext(self):
        open_path(str(installer.extension_dir()))

    def copy_ext(self):
        self.clipboard_clear()
        self.clipboard_append(str(installer.extension_dir()))

    def open_browser(self, label):
        if not osutil.open_extensions_page(label):
            messagebox.showinfo("Xload", f"Could not start {label}. Open its extensions page by hand.",
                                parent=self)

    def browse(self):
        d = filedialog.askdirectory(parent=self, initialdir=self.v_dir.get())
        if d:
            self.v_dir.set(d)

    def save(self):
        st = self.st
        try:
            st["download_dir"] = self.v_dir.get().strip() or st["download_dir"]
            st["use_category_folders"] = self.v_cat.get()
            st["monitor_clipboard"] = self.v_clip.get()
            st["clipboard_exts"] = self.v_exts.get()
            st["show_complete_dialog"] = self.v_done.get()
            st["close_to_tray"] = self.v_tray.get()
            st["notify"] = self.v_notify.get()
            st["show_progress_window"] = self.v_prog.get()
            st["browser_confirm"] = self.v_confirm.get()
            if installer.can_autostart() and self.v_auto.get() != installer.autostart_enabled():
                installer.set_autostart(self.v_auto.get())
            st["connections"] = max(1, min(32, int(self.v_conn.get())))
            st["max_active"] = max(1, int(self.v_act.get()))
            st["retries"] = max(0, int(self.v_ret.get()))
            st["timeout"] = max(5, int(self.v_to.get()))
            st["proxy"] = self.v_proxy.get().strip()
            st["user_agent"] = self.v_ua.get().strip() or st["user_agent"]
            st["verify_ssl"] = self.v_ssl.get()
            st["browser_port"] = int(self.v_port.get())
            self.app.mgr.set_speed_limit(int(self.v_lim.get()))
        except (ValueError, tk.TclError):
            messagebox.showwarning("Xload", "Please check the numbers you entered.", parent=self)
            return
        st.save()
        self.app.sync_limit_box()
        self.destroy()


class SchedulerDialog(tk.Toplevel):
    DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

    def __init__(self, app):
        super().__init__(app.root)
        self.app = app
        sc = app.mgr.settings["scheduler"]
        self.title("Scheduler")
        self.transient(app.root)
        f = ttk.Frame(self, padding=12)
        f.pack(fill="both", expand=True)
        pad = {"padx": 6, "pady": 4}
        self.v_en = tk.BooleanVar(value=sc["enabled"])
        ttk.Checkbutton(f, text="Start the download queue automatically", variable=self.v_en).grid(
            row=0, column=0, columnspan=8, sticky="w", **pad)
        self.v_start = tk.StringVar(value=sc["start_time"])
        self.v_stop = tk.StringVar(value=sc["stop_time"])
        ttk.Label(f, text="Start at (HH:MM)").grid(row=1, column=0, sticky="w", **pad)
        ttk.Entry(f, textvariable=self.v_start, width=8).grid(row=1, column=1, columnspan=2, sticky="w", **pad)
        ttk.Label(f, text="Stop at (optional)").grid(row=2, column=0, sticky="w", **pad)
        ttk.Entry(f, textvariable=self.v_stop, width=8).grid(row=2, column=1, columnspan=2, sticky="w", **pad)
        ttk.Label(f, text="Days").grid(row=3, column=0, sticky="w", **pad)
        self.v_days = []
        for i, d in enumerate(self.DAYS):
            v = tk.BooleanVar(value=i in sc["days"])
            ttk.Checkbutton(f, text=d, variable=v).grid(row=3, column=1 + i, sticky="w")
            self.v_days.append(v)
        ttk.Label(f, text="When the queue is done").grid(row=4, column=0, sticky="w", **pad)
        self.v_after = tk.StringVar(value=sc["after_done"])
        ttk.Combobox(f, textvariable=self.v_after, state="readonly", width=12,
                     values=["none", "exit", "sleep", "hibernate", "shutdown"]).grid(
            row=4, column=1, columnspan=3, sticky="w", **pad)
        ttk.Label(f, text="Tip: night packages are often cheaper and faster. Set 02:00 and 'shutdown'.",
                  foreground="#666").grid(row=5, column=0, columnspan=8, sticky="w", **pad)
        b = ttk.Frame(f)
        b.grid(row=6, column=0, columnspan=8, sticky="e")
        ttk.Button(b, text="Save", command=self.save).pack(side="left", padx=4)
        ttk.Button(b, text="Cancel", command=self.destroy).pack(side="left")

    def save(self):
        for t in (self.v_start.get(), self.v_stop.get()):
            if t and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", t):
                messagebox.showwarning("Xload", "Use 24 hour time like 02:00 or 23:30.", parent=self)
                return
        st = self.app.mgr.settings
        st["scheduler"] = {"enabled": self.v_en.get(), "start_time": self.v_start.get(),
                           "stop_time": self.v_stop.get(),
                           "days": [i for i, v in enumerate(self.v_days) if v.get()],
                           "after_done": self.v_after.get()}
        st.save()
        self.destroy()


class Tray:
    """Notification area icon (needs pystray; Xload still works without it)."""

    def __init__(self, app):
        self.app = app
        self.icon = None
        if osutil.IS_MAC:
            return
        try:
            import pystray
            from PIL import Image
        except Exception:                            # noqa: BLE001 (missing, or no tray on this desktop)
            return
        ui = app.ui
        mgr = app.mgr
        menu = pystray.Menu(
            pystray.MenuItem("Open Xload", lambda: ui(app.show), default=True),
            pystray.MenuItem("Add URL...", lambda: ui(lambda: (app.show(), app.add_url()))),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Resume all", lambda: ui(mgr.resume_all)),
            pystray.MenuItem("Pause all", lambda: ui(mgr.pause_all)),
            pystray.MenuItem("Start queue", lambda: ui(mgr.start_queue)),
            pystray.MenuItem("Stop queue", lambda: ui(mgr.stop_queue)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(CREDIT, lambda: webbrowser.open(WEBSITE)),
            pystray.MenuItem("Exit", lambda: ui(lambda: app.quit(confirm=False))),
        )
        try:
            img = Image.open(installer.resource("assets", "xload.png"))
            self.icon = pystray.Icon("Xload", img, "Xload", menu)
            self.icon.run_detached()
        except Exception:                            # noqa: BLE001
            self.icon = None

    def notify(self, text, title="Xload"):
        if self.icon:
            try:
                self.icon.notify(text, title)
            except Exception:                        # noqa: BLE001
                pass

    def tooltip(self, text):
        if self.icon:
            self.icon.title = text[:120]

    def stop(self):
        if self.icon:
            self.icon.stop()


# ================================================================== main window
class App:
    COLS = [("name", "File name", 260), ("size", "Size", 85), ("done", "Downloaded", 170),
            ("progress", "Progress", 75),
            ("status", "Status", 115), ("speed", "Speed", 90), ("eta", "Time left", 80),
            ("added", "Added", 120)]

    def __init__(self, mgr: Manager, initial_urls=(), hidden=False):
        enable_dpi()
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(installer.APP_ID)
        except Exception:                            # noqa: BLE001
            pass
        self.mgr = mgr
        self.root = tk.Tk()
        if hidden:
            self.root.withdraw()
        self.root.title(f"Xload {__version__}")
        self.ui_scale = max(1.0, self.root.winfo_fpixels("1i") / 96)
        w = min(int(1150 * self.ui_scale), int(self.root.winfo_screenwidth() * 0.9))
        h = min(int(620 * self.ui_scale), int(self.root.winfo_screenheight() * 0.85))
        self.root.geometry(f"{w}x{h}")
        self.root.minsize(800, 420)
        set_app_icon(self.root)
        style = ttk.Style()
        for theme in ("vista", "aqua", "clam"):          # native look on Windows and macOS
            if theme in style.theme_names():
                style.theme_use(theme)
                break
        style.configure("Treeview", rowheight=26)
        style.configure("Tool.TButton", padding=(10, 6))
        self.filter = "All downloads"
        self.sort_col, self.sort_rev = "added", True
        self._last_clip = ""
        self._build()
        self.server = start_server(mgr, mgr.settings["browser_port"])
        self.dialogs = {}
        self._was_running = set()
        self.tray = Tray(self)
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.after(300, self.poll)
        self.root.after(1500, self.watch_clipboard)
        for u in initial_urls:
            self.root.after(500, lambda u=u: AddDialog(self, u))

    def ui(self, fn):
        """Run fn on the Tk thread (safe to call from any thread)."""
        self.mgr.events.put(("ui", fn))

    def show(self):
        self.root.deiconify()
        self.root.state("normal")
        try:
            ctypes.windll.user32.ShowWindow(int(self.root.wm_frame(), 16), 9)   # SW_RESTORE
        except Exception:                            # noqa: BLE001
            pass
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.after(200, lambda: self.root.attributes("-topmost", False))
        self.root.focus_force()

    def on_close(self):
        if self.mgr.settings["close_to_tray"] and self.tray.icon:
            self.root.withdraw()
            if not getattr(self, "_tray_hint", False):
                self._tray_hint = True
                self.tray.notify("Xload is still running in the tray. Right-click the icon to exit.")
        else:
            self.quit()

    # ------------------------------------------------------------- layout
    def _build(self):
        r = self.root
        menu = tk.Menu(r)
        m = tk.Menu(menu, tearoff=0)
        m.add_command(label="Add URL...", accelerator="Ctrl+N", command=self.add_url)
        m.add_command(label="Add batch download...", command=lambda: BatchDialog(self))
        m.add_command(label="Grab links from a page...", command=lambda: GrabberDialog(self))
        m.add_command(label="Download video from a page (yt-dlp)...", command=self.grab_video)
        m.add_separator()
        m.add_command(label="Import list of links...", command=self.import_list)
        m.add_command(label="Export list of links...", command=self.export_list)
        m.add_separator()
        m.add_command(label="Exit", command=self.quit)
        menu.add_cascade(label="Tasks", menu=m)
        m = tk.Menu(menu, tearoff=0)
        m.add_command(label="Resume", command=self.resume)
        m.add_command(label="Pause", command=self.pause)
        m.add_command(label="Restart from zero", command=self.restart)
        m.add_command(label="Resume all", command=self.mgr.resume_all)
        m.add_command(label="Pause all", command=self.mgr.pause_all)
        m.add_separator()
        m.add_command(label="Delete", accelerator="Del", command=self.delete)
        m.add_command(label="Delete all finished", command=self.delete_finished)
        m.add_separator()
        m.add_command(label="Properties / progress", command=self.properties)
        menu.add_cascade(label="Downloads", menu=m)
        m = tk.Menu(menu, tearoff=0)
        m.add_command(label="Start queue", command=self.mgr.start_queue)
        m.add_command(label="Stop queue", command=self.mgr.stop_queue)
        m.add_command(label="Add selected to queue", command=self.to_queue)
        m.add_command(label="Scheduler...", command=lambda: SchedulerDialog(self))
        menu.add_cascade(label="Queue", menu=m)
        menu.add_command(label="Options", command=lambda: OptionsDialog(self))
        m = tk.Menu(menu, tearoff=0)
        if installer.frozen() and osutil.IS_WIN:
            if installer.running_installed():
                m.add_command(label="Uninstall Xload...", command=self.do_uninstall)
            else:
                m.add_command(label="Install Xload on this PC...", command=self.do_install)
        m.add_command(label="About Xload", command=self.about)
        menu.add_cascade(label="Help", menu=m)
        r.config(menu=menu)

        tb = ttk.Frame(r, padding=(6, 6, 6, 2))
        tb.pack(fill="x")
        for text, cmd in [("+ Add URL", self.add_url), ("Resume", self.resume), ("Pause", self.pause),
                          ("Pause all", self.mgr.pause_all), ("Delete", self.delete),
                          ("Start queue", self.mgr.start_queue), ("Stop queue", self.mgr.stop_queue),
                          ("Scheduler", lambda: SchedulerDialog(self)),
                          ("Grabber", lambda: GrabberDialog(self)),
                          ("Options", lambda: OptionsDialog(self))]:
            ttk.Button(tb, text=text, command=cmd, style="Tool.TButton").pack(side="left", padx=2)

        body = ttk.PanedWindow(r, orient="horizontal")
        body.pack(fill="both", expand=True, padx=6, pady=4)
        self.cats = ttk.Treeview(body, show="tree", selectmode="browse")
        body.add(self.cats, weight=0)
        for s in STATUS_FILTERS:
            self.cats.insert("", "end", iid=s, text=s, open=True)
        for c in list(CATEGORIES) + ["General"]:
            self.cats.insert("All downloads", "end", iid=c, text=c)
        self.cats.selection_set("All downloads")
        self.cats.bind("<<TreeviewSelect>>", self._on_filter)

        right = ttk.Frame(body)
        body.add(right, weight=1)
        self.tree = ttk.Treeview(right, columns=[c[0] for c in self.COLS], show="headings")
        for key, label, width in self.COLS:
            self.tree.heading(key, text=label, command=lambda k=key: self._sort(k))
            self.tree.column(key, width=int(width * self.ui_scale), stretch=key == "name",
                             anchor="w" if key == "name" else "center")
        sb = ttk.Scrollbar(right, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tree.tag_configure("done", foreground="#2f855a")
        self.tree.tag_configure("err", foreground="#c53030")
        self.tree.tag_configure("run", foreground="#2b6cb0")
        self.tree.bind("<Double-1>", lambda _e: self.on_double())
        self.tree.bind("<Button-3>", self._popup)
        self.tree.bind("<Delete>", lambda _e: self.delete())
        r.bind_all("<Control-n>", lambda _e: self.add_url())
        if osutil.IS_MAC:
            r.bind_all("<Command-n>", lambda _e: self.add_url())

        self.ctx = tk.Menu(r, tearoff=0)
        for label, cmd in [("Open", self.open_file), ("Open folder", self.open_folder),
                           ("Resume", self.resume), ("Pause", self.pause),
                           ("Restart from zero", self.restart), ("Add to queue", self.to_queue),
                           ("Copy address", self.copy_url), ("Properties", self.properties),
                           ("Delete", self.delete)]:
            self.ctx.add_command(label=label, command=cmd)

        st = ttk.Frame(r, padding=(8, 2))
        st.pack(fill="x")
        self.v_status = tk.StringVar()
        ttk.Label(st, textvariable=self.v_status).pack(side="left")
        credit_link(st, foreground="#2b6cb0").pack(side="right", padx=10)
        self.v_limit = tk.StringVar()
        box = ttk.Combobox(st, textvariable=self.v_limit, width=12, values=[
            "Unlimited", "50 KB/s", "100 KB/s", "250 KB/s", "500 KB/s", "1000 KB/s", "2000 KB/s"])
        box.pack(side="right")
        box.bind("<<ComboboxSelected>>", self._limit_changed)
        box.bind("<Return>", self._limit_changed)
        ttk.Label(st, text="Speed limit").pack(side="right", padx=4)
        self.sync_limit_box()

    def sync_limit_box(self):
        kb = self.mgr.settings["speed_limit_kb"]
        self.v_limit.set("Unlimited" if not kb else f"{kb} KB/s")

    def _limit_changed(self, _e=None):
        m = re.search(r"\d+", self.v_limit.get())
        self.mgr.set_speed_limit(int(m.group()) if m else 0)
        self.sync_limit_box()

    # ---------------------------------------------------------- list view
    def _on_filter(self, _e=None):
        sel = self.cats.selection()
        self.filter = sel[0] if sel else "All downloads"
        self.refresh(force=True)

    def _visible(self):
        f = self.filter
        out = []
        for d in list(self.mgr.downloads):
            if f == "Unfinished" and d.status == COMPLETE:
                continue
            if f == "Finished" and d.status != COMPLETE:
                continue
            if f == "Queued" and d.status != QUEUED:
                continue
            if f not in STATUS_FILTERS and self.mgr.category(d) != f:
                continue
            out.append(d)
        key = {"name": lambda d: d.filename.lower(), "size": lambda d: d.size,
               "progress": lambda d: d.progress, "done": lambda d: d.downloaded, "status": lambda d: d.status,
               "speed": lambda d: d.speed, "eta": lambda d: d.eta or 0,
               "added": lambda d: d.added}[self.sort_col]
        return sorted(out, key=key, reverse=self.sort_rev)

    def _sort(self, col):
        self.sort_rev = not self.sort_rev if self.sort_col == col else False
        self.sort_col = col
        self.refresh(force=True)

    def refresh(self, force=False):
        items = self._visible()
        ids = [d.id for d in items]
        current = list(self.tree.get_children())
        if force or current != ids:
            sel = self.tree.selection()
            self.tree.delete(*current)
            for d in items:
                self.tree.insert("", "end", iid=d.id)
            self.tree.selection_set([i for i in sel if i in ids])
        for d in items:
            status = d.status
            if d.status == COMPLETE and d.checksum_ok is False:
                status = "Done, bad checksum"
            elif d.status == ERROR:
                status = "Error"
            tag = {COMPLETE: "done", ERROR: "err", DOWNLOADING: "run"}.get(d.status, "")
            self.tree.item(d.id, tags=(tag,), values=(
                d.filename, human_size(d.size),
                human_size(d.size) if d.status == COMPLETE else (
                    f"{human_size(d.downloaded)} / {human_size(d.size)}" if d.size > 0
                    else human_size(d.downloaded)),
                f"{d.progress:.1f}%", status,
                f"{human_size(d.speed)}/s" if d.running and d.speed else "",
                human_time(d.eta) if d.running else "",
                time.strftime("%d %b %Y %H:%M", time.localtime(d.added))))
        act = len(self.mgr.active())
        q = " | Queue running" if self.mgr.queue_running else ""
        self.v_status.set(f"{act} active | {len(self.mgr.downloads)} total | "
                          f"Speed {human_size(self.mgr.total_speed())}/s{q}")
        self.root.title(f"Xload {__version__}" + (f"  ({human_size(self.mgr.total_speed())}/s)" if act else ""))

    def selected(self):
        return [d for d in (self.mgr.find(i) for i in self.tree.selection()) if d]

    # ------------------------------------------------------------- actions
    def add_url(self, url=""):
        if not url:
            try:
                clip = self.root.clipboard_get().strip()
                url = clip if URL_RE.match(clip) else ""
            except tk.TclError:
                pass
        AddDialog(self, url)

    def resume(self):
        for d in self.selected():
            if d.status != COMPLETE:
                d.start()

    def pause(self):
        for d in self.selected():
            d.pause()
        self.mgr.save()

    def restart(self):
        sel = self.selected()
        if sel and messagebox.askyesno("Xload", "Throw away progress and download again from zero?"):
            for d in sel:
                if d.status == COMPLETE:
                    d.status = STOPPED
                d.restart()
                d.start()

    def to_queue(self):
        for d in self.selected():
            if d.status != COMPLETE and not d.running:
                d.status = QUEUED
        self.mgr.save()

    def delete(self):
        sel = self.selected()
        if not sel:
            return
        done = [d for d in sel if d.status == COMPLETE]
        ans = messagebox.askyesnocancel(
            "Delete", f"Remove {len(sel)} item(s) from the list?\n\n"
                      "Yes: remove from list and also delete the downloaded file(s)\n"
                      "No: remove from list only, keep the file(s)") if done else (
            True if messagebox.askyesno("Delete", f"Remove {len(sel)} unfinished item(s)? "
                                                  "Their partial data will be deleted.") else None)
        if ans is None:
            return
        for d in sel:
            self.mgr.remove(d, delete_file=bool(ans))
        self.refresh(force=True)

    def delete_finished(self):
        for d in [d for d in self.mgr.downloads if d.status == COMPLETE]:
            self.mgr.remove(d)
        self.refresh(force=True)

    def properties(self):
        for d in self.selected()[:3]:
            self.open_progress(d)

    def open_progress(self, d):
        dlg = self.dialogs.get(d.id)
        if dlg and dlg.winfo_exists():
            dlg.deiconify()
            dlg.lift()
        else:
            ProgressDialog(self, d)

    def on_double(self):
        sel = self.selected()
        if sel and sel[0].status == COMPLETE:
            self.open_file()
        else:
            self.properties()

    def open_file(self):
        for d in self.selected()[:1]:
            open_path(str(d.path)) if d.path.exists() else messagebox.showinfo("Xload", "File not found.")

    def open_folder(self):
        for d in self.selected()[:1]:
            show_in_folder(str(d.path if d.status == COMPLETE else d.part_path))

    def copy_url(self):
        sel = self.selected()
        if sel:
            self.root.clipboard_clear()
            self.root.clipboard_append("\n".join(d.url for d in sel))

    def _popup(self, e):
        row = self.tree.identify_row(e.y)
        if row:
            if row not in self.tree.selection():
                self.tree.selection_set(row)
            self.ctx.tk_popup(e.x_root, e.y_root)

    def import_list(self):
        p = filedialog.askopenfilename(filetypes=[("Text files", "*.txt"), ("All files", "*.*")])
        if not p:
            return
        with open(p, encoding="utf-8", errors="ignore") as f:
            urls = [l.strip() for l in f if URL_RE.match(l.strip())]
        for u in urls:
            self.mgr.add(u, start=False, queued=True)
        self.refresh(force=True)
        messagebox.showinfo("Xload", f"Added {len(urls)} links to the queue.")

    def export_list(self):
        p = filedialog.asksaveasfilename(defaultextension=".txt", filetypes=[("Text files", "*.txt")])
        if p:
            with open(p, "w", encoding="utf-8") as f:
                f.write("\n".join(d.url for d in self.mgr.downloads))

    def grab_video(self):
        exe = shutil.which("yt-dlp")
        if not exe:
            if messagebox.askyesno("Xload", "Video grabbing uses the free yt-dlp tool, which is not "
                                            "installed.\n\nInstall it with:  pip install yt-dlp\n\n"
                                            "Open the yt-dlp page now?"):
                webbrowser.open("https://github.com/yt-dlp/yt-dlp")
            return
        win = tk.Toplevel(self.root)
        win.title("Download video from a page")
        win.transient(self.root)
        f = ttk.Frame(win, padding=10)
        f.pack(fill="both")
        v_url, v_q = tk.StringVar(), tk.StringVar(value="best")
        ttk.Label(f, text="Video page URL").grid(row=0, column=0, sticky="w")
        ttk.Entry(f, textvariable=v_url, width=70).grid(row=0, column=1, padx=4)
        ttk.Label(f, text="Quality").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Combobox(f, textvariable=v_q, state="readonly", width=20, values=[
            "best", "best[height<=1080]", "best[height<=720]", "best[height<=480]",
            "best[height<=360]", "bestaudio"]).grid(row=1, column=1, sticky="w", padx=4)
        v_info = tk.StringVar(value="Xload finds the direct video file, then downloads it with many connections.")
        ttk.Label(f, textvariable=v_info, foreground="#555").grid(row=2, column=0, columnspan=2, sticky="w")

        def go():
            page = v_url.get().strip()
            if not URL_RE.match(page):
                return
            v_info.set("Finding the video file...")

            def work():
                try:
                    out = subprocess.run([exe, "-f", v_q.get(), "--no-playlist", "-g", "--get-filename",
                                          "-o", "%(title).150s.%(ext)s", page],
                                         capture_output=True, text=True, timeout=120,
                                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                    lines = [l for l in out.stdout.splitlines() if l.strip()]
                    if out.returncode != 0 or len(lines) < 2:
                        raise RuntimeError((out.stderr or "no video found").strip().splitlines()[-1])
                    direct, name = lines[0], lines[-1]
                    self.root.after(0, lambda: (self.mgr.add(direct, filename=name, referer=page),
                                                self.refresh(force=True), win.destroy()))
                except Exception as e:               # noqa: BLE001
                    self.root.after(0, lambda e=e: v_info.set(f"Error: {e}"))
            threading.Thread(target=work, daemon=True).start()
        ttk.Button(f, text="Download", command=go).grid(row=3, column=1, sticky="e", pady=6)

    def do_install(self):
        try:
            exe = installer.install(desktop=True)
        except Exception as e:                       # noqa: BLE001
            messagebox.showerror("Xload", f"Install failed: {e}")
            return
        if messagebox.askyesno("Xload", "Xload is installed. Close this copy and open the installed one?"):
            self.quit(confirm=True)
            subprocess.Popen([str(exe)])

    def do_uninstall(self):
        subprocess.Popen([str(installer.INSTALLED_EXE), "--uninstall"])
        self.quit(confirm=True)

    def about(self):
        win = tk.Toplevel(self.root)
        win.title("About Xload")
        win.transient(self.root)
        win.resizable(False, False)
        f = ttk.Frame(win, padding=18)
        f.pack()
        try:
            img = tk.PhotoImage(file=str(installer.resource("assets", "xload.png"))).subsample(4)
            lbl = ttk.Label(f, image=img)
            lbl.image = img
            lbl.pack()
        except tk.TclError:
            pass
        ttk.Label(f, text=f"Xload {__version__}", font=("Segoe UI", 14, "bold")).pack(pady=(6, 2))
        ttk.Label(f, justify="center", text=(
            "Free and open source download manager.\n"
            "Many connections per file, pause and resume, queue, scheduler,\n"
            "speed limit, browser and clipboard capture.\n"
            "No ads, no pop-ups, no tracking.")).pack(pady=4)
        credit_link(f, font=("Segoe UI", 11, "bold underline")).pack(pady=(8, 2))
        src = ttk.Label(f, text="Source code on GitHub", foreground="#2b6cb0", cursor="hand2")
        src.pack()
        src.bind("<Button-1>", lambda _e: webbrowser.open(REPO_URL))
        ttk.Button(f, text="Close", command=win.destroy).pack(pady=(12, 0))

    # ----------------------------------------------------------- background
    def poll(self):
        try:
            while True:
                kind, data = self.mgr.events.get_nowait()
                if kind == "ui":
                    data()
                    continue
                if kind == "show":
                    self.show()
                    continue
                if kind == "add":
                    items = data
                    if not self.mgr.settings["browser_confirm"]:
                        for i in items:
                            self.mgr.add(i["url"], filename=i.get("filename") or None,
                                         referer=i.get("referer", ""), cookies=i.get("cookies", ""))
                        self.tray.notify(f"Started {len(items)} download(s) from the browser.")
                        self.refresh(force=True)
                    elif len(items) == 1:
                        i = items[0]
                        AddDialog(self, i["url"], i.get("referer", ""), i.get("cookies", ""),
                                  i.get("filename", ""))
                    else:
                        for i in items:
                            self.mgr.add(i["url"], start=False, queued=True, referer=i.get("referer", ""))
                        self.refresh(force=True)
                elif kind == "finished":
                    self.mgr.save()
                    self._finished(data)
                elif kind == "info":
                    self.v_status.set(data)
                elif kind == "exit":
                    self.quit(confirm=False)
                    return
        except Exception:                            # noqa: BLE001 (queue.Empty)
            pass
        running = {d.id for d in self.mgr.downloads if d.running}
        if self.mgr.settings["show_progress_window"] and self.root.state() != "withdrawn":
            for d in self.mgr.downloads:
                if (d.id in running and d.id not in self._was_running
                        and not getattr(d, "from_queue", False) and d.id not in self.dialogs):
                    self.open_progress(d)
        self._was_running = running
        self.refresh()
        self.root.after(400, self.poll)

    def _finished(self, d):
        if d.status == ERROR:
            self.v_status.set(f"Failed: {d.filename}: {d.error}")
            if self.mgr.settings["notify"]:
                self.tray.notify(f"{d.filename}: {d.error}", "Download failed")
            return
        if self.mgr.settings["notify"]:
            self.tray.notify(f"{d.filename} ({human_size(d.size)})", "Download complete")
        if not self.mgr.settings["show_complete_dialog"] or getattr(d, "from_queue", False):
            return
        win = tk.Toplevel(self.root)
        win.title("Download complete")
        win.attributes("-topmost", True)
        f = ttk.Frame(win, padding=12)
        f.pack()
        msg = f"{d.filename}\n{human_size(d.size)} saved to\n{d.folder}"
        if d.checksum_ok is not None:
            msg += "\n\nChecksum: " + ("OK" if d.checksum_ok else "DOES NOT MATCH")
        ttk.Label(f, text=msg, justify="left").pack(anchor="w")
        b = ttk.Frame(f)
        b.pack(anchor="e", pady=(10, 0))
        ttk.Button(b, text="Open", command=lambda: (open_path(str(d.path)), win.destroy())).pack(side="left", padx=3)
        ttk.Button(b, text="Open folder", command=lambda: (show_in_folder(str(d.path)), win.destroy())).pack(side="left", padx=3)
        ttk.Button(b, text="Close", command=win.destroy).pack(side="left", padx=3)
        self.root.bell()

    def watch_clipboard(self):
        st = self.mgr.settings
        if st["monitor_clipboard"]:
            try:
                clip = self.root.clipboard_get().strip()
            except tk.TclError:
                clip = ""
            if clip and clip != self._last_clip:
                first = not self._last_clip
                self._last_clip = clip
                exts = {e.lower().lstrip(".") for e in st["clipboard_exts"].split()}
                ext = clip.split("?")[0].rsplit(".", 1)[-1].lower()
                known = any(d.url == clip for d in self.mgr.downloads)
                if not first and URL_RE.match(clip) and ext in exts and not known:
                    AddDialog(self, clip)
        self.root.after(1500, self.watch_clipboard)

    def quit(self, confirm=True):
        if confirm and self.mgr.active():
            if not messagebox.askyesno("Xload", "Downloads are running. Pause them and exit?\n"
                                                "They will resume from the same point next time."):
                return
        self.tray.stop()
        if self.server:
            self.server.shutdown()
        self.mgr.shutdown()
        self.root.destroy()

    def run(self):
        self.root.mainloop()


def ask_install(root=None):
    """Offer to install when the exe runs from Downloads or another folder. Returns True if relaunched."""
    win = tk.Tk()
    win.withdraw()
    set_app_icon(win)
    ans = messagebox.askyesnocancel(
        "Install Xload",
        "Install Xload on this PC?\n\n"
        "It adds Xload to the Start menu and the desktop, and to Settings > Apps.\n"
        "No admin rights are needed.\n\n"
        "Yes: install and open\nNo: just run it from here this time", parent=win)
    if ans is None:
        win.destroy()
        sys.exit(0)
    if ans:
        try:
            exe = installer.install(desktop=True)
            win.destroy()
            subprocess.Popen([str(exe)], close_fds=True)
            return True
        except Exception as e:                       # noqa: BLE001
            messagebox.showerror("Xload", f"Install failed: {e}", parent=win)
    win.destroy()
    return False


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if "--uninstall" in argv and osutil.IS_WIN:
        win = tk.Tk()
        win.withdraw()
        if messagebox.askyesno("Uninstall Xload", "Remove Xload from this PC?", parent=win):
            keep = messagebox.askyesno("Uninstall Xload", "Keep your download list and settings?", parent=win)
            installer.uninstall(remove_data=not keep)
            messagebox.showinfo("Xload", "Xload was removed.", parent=win)
        win.destroy()
        return
    if "--install" in argv and installer.frozen() and osutil.IS_WIN:
        subprocess.Popen([str(installer.install(desktop="--no-desktop" not in argv))])
        return
    urls = [a for a in argv if URL_RE.match(a)]
    # single instance: if Xload already runs, hand the links over (or show it) and stop
    port = Settings()["browser_port"]
    try:
        if requests.get(f"http://127.0.0.1:{port}/ping", timeout=0.6).json().get("app") == "Xload":
            if urls:
                requests.post(f"http://127.0.0.1:{port}/add", json={"items": [{"url": u} for u in urls]},
                              headers={"X-Xload": "1"}, timeout=3)
            else:
                requests.post(f"http://127.0.0.1:{port}/show", json={}, headers={"X-Xload": "1"}, timeout=3)
            return
    except (requests.RequestException, ValueError):
        pass
    if (osutil.IS_WIN and installer.frozen() and not installer.running_installed()
            and not installer.is_installed()
            and "--portable" not in argv and ask_install()):
        return
    App(Manager(), urls, hidden="--tray" in argv).run()
