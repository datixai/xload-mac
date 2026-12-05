"""Multi-connection download engine for Xload.

One download is split into byte-range segments that are fetched in parallel
over separate connections and written straight into one .xload part file.
When a connection finishes early, the largest remaining segment is split in
two and a new connection takes the second half (dynamic segmentation), so
every connection stays busy until the end. Progress is saved, so a paused or
crashed download resumes where it stopped.
"""
import hashlib
import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import unquote, urlparse

import requests

CHUNK = 64 * 1024
MIN_SEGMENT = 1024 * 1024          # do not plan segments smaller than 1 MB
MIN_SPLIT = 512 * 1024             # do not split a remainder smaller than 2 x 512 KB

QUEUED, DOWNLOADING, PAUSED, COMPLETE, ERROR, STOPPED, VERIFYING = (
    "Queued", "Downloading", "Paused", "Complete", "Error", "Stopped", "Verifying")

SYNC_EVERY = 2.0                   # seconds between forcing written data onto the disk
FOUR_GB = 4 * 1024 ** 3

FATAL_CODES = {400, 401, 403, 404, 405, 410, 451}


class SpeedLimiter:
    """Token bucket shared by many connections. rate is bytes per second, 0 = no limit."""

    def __init__(self, rate=0):
        self.rate = rate
        self._allow = 0.0
        self._last = time.monotonic()
        self._lock = threading.Lock()

    def set_rate(self, rate):
        with self._lock:
            self.rate = max(0, int(rate))
            self._allow = 0.0

    def consume(self, n):
        if self.rate <= 0:
            return
        with self._lock:
            now = time.monotonic()
            self._allow = min(self.rate, self._allow + (now - self._last) * self.rate)
            self._last = now
            self._allow -= n
            wait = -self._allow / self.rate if self._allow < 0 else 0
        if wait > 0:
            time.sleep(min(wait, 2))


def safe_name(name):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    return name[:200] or "download"


def name_from_url(url):
    path = unquote(urlparse(url).path)
    return safe_name(path.rsplit("/", 1)[-1] or "download")


def name_from_disposition(value):
    if not value:
        return None
    m = re.search(r"filename\*\s*=\s*[^']*'[^']*'([^;]+)", value, re.I)
    if m:
        return safe_name(unquote(m.group(1).strip().strip('"')))
    m = re.search(r'filename\s*=\s*"?([^";]+)"?', value, re.I)
    if m:
        return safe_name(unquote(m.group(1).strip()))
    return None


def unique_path(path: Path) -> Path:
    if not path.exists() and not Path(str(path) + ".xload").exists():
        return path
    stem, suf = path.stem, path.suffix
    i = 1
    while True:
        cand = path.with_name(f"{stem} ({i}){suf}")
        if not cand.exists() and not Path(str(cand) + ".xload").exists():
            return cand
        i += 1


def human_size(n):
    if n is None or n < 0:
        return "Unknown"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.2f} {unit}"
        n /= 1024


def human_time(sec):
    if sec is None or sec < 0 or sec > 360000:
        return ""
    sec = int(sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}h {m:02d}m" if h else (f"{m}m {s:02d}s" if m else f"{s}s")


def _set_sparse(f):
    """Mark a file sparse on NTFS, so writing far into a huge file does not stall while
    Windows fills everything before it with zeros. Harmless if it fails."""
    if os.name != "nt":
        return
    try:
        import ctypes
        import msvcrt
        from ctypes import wintypes
        k32 = ctypes.windll.kernel32
        k32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                        ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                                        ctypes.c_void_p]
        ret = wintypes.DWORD()
        k32.DeviceIoControl(msvcrt.get_osfhandle(f.fileno()), 0x900C4, None, 0, None, 0,
                            ctypes.byref(ret), None)        # FSCTL_SET_SPARSE
    except Exception:                                # noqa: BLE001
        pass


def filesystem_of(folder):
    """Return the file system name of the drive holding folder, e.g. NTFS, exFAT, FAT32."""
    if os.name != "nt":
        return _unix_filesystem_of(folder)
    try:
        import ctypes
        root = os.path.splitdrive(os.path.abspath(folder))[0] + "\\"
        name = ctypes.create_unicode_buffer(64)
        ok = ctypes.windll.kernel32.GetVolumeInformationW(root, None, 0, None, None, None, name, 64)
        return name.value if ok else ""
    except Exception:                                # noqa: BLE001
        return ""


def _unix_filesystem_of(folder):
    """macOS and Linux: find the mount that holds folder and report FAT drives as FAT32."""
    import subprocess
    path = os.path.realpath(folder)
    while not os.path.exists(path):
        path = os.path.dirname(path)
    mounts = []
    try:
        if os.path.exists("/proc/mounts"):
            with open("/proc/mounts") as f:
                for line in f:
                    parts = line.split()
                    mounts.append((parts[1].replace("\040", " "), parts[2]))
        else:
            out = subprocess.run(["mount"], capture_output=True, text=True, timeout=5).stdout
            for line in out.splitlines():
                m = re.match(r".+? on (.+) \(([^,)]+)", line)
                if m:
                    mounts.append((m.group(1), m.group(2)))
    except (OSError, subprocess.SubprocessError):
        return ""
    best = max((m for m in mounts if path == m[0] or path.startswith(m[0].rstrip("/") + "/")),
               key=lambda m: len(m[0]), default=None)
    if not best:
        return ""
    return "FAT32" if best[1].lower() in ("vfat", "msdos", "fat", "fat32") else best[1]


class Segment:
    __slots__ = ("start", "end", "pos", "saved", "active", "state", "conn_no")

    def __init__(self, start, end, pos=None):
        self.start, self.end = start, end            # end is inclusive, None = unknown
        self.pos = start if pos is None else pos     # next byte to write
        self.saved = self.pos                        # bytes before this are safely on the disk
        self.active = False
        self.state = "Waiting"
        self.conn_no = 0                             # which connection works on it (1..n)

    @property
    def done(self):
        return self.end is not None and self.pos > self.end

    def remaining(self):
        return -1 if self.end is None else self.end - self.pos + 1


class Download:
    def __init__(self, url, folder, filename=None, settings=None, global_limiter=None, **opts):
        self.id = opts.get("id") or uuid.uuid4().hex[:12]
        self.url = url
        self.folder = folder
        self.filename = safe_name(filename) if filename else name_from_url(url)
        self.name_locked = bool(filename) or opts.get("name_locked", False)
        self.size = opts.get("size", -1)
        self.resumable = opts.get("resumable", False)
        self.segments = [Segment(*s) for s in opts.get("segments", [])]
        self.status = opts.get("status", STOPPED)
        self.error = opts.get("error", "")
        self.added = opts.get("added", time.time())
        self.finished = opts.get("finished", 0)
        self.referer = opts.get("referer", "")
        self.cookies = opts.get("cookies", "")
        self.user = opts.get("user", "")
        self.password = opts.get("password", "")
        self.checksum = opts.get("checksum", "")     # "sha256:abc..." or "md5:..."
        self.checksum_ok = opts.get("checksum_ok")
        self.description = opts.get("description", "")
        self.connections = opts.get("connections") or (settings["connections"] if settings else 8)
        self.limit_kb = opts.get("limit_kb", 0)
        self.etag = opts.get("etag", "")
        self.last_modified = opts.get("last_modified", "")
        self.retryable = opts.get("retryable", False)   # error was a network problem: retry later
        self.verify_progress = 0.0
        self.settings = settings
        self.global_limiter = global_limiter or SpeedLimiter()
        self.limiter = SpeedLimiter(self.limit_kb * 1024)
        self.speed = 0.0
        self.eta = None
        self.on_finish = None          # callback(download)
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread = None
        self._fatal = None

    # ------------------------------------------------------------------ state
    @property
    def path(self):
        return Path(self.folder) / self.filename

    @property
    def part_path(self):
        return Path(str(self.path) + ".xload")

    @property
    def downloaded(self):
        return sum(s.pos - s.start for s in self.segments)

    @property
    def progress(self):
        if self.status == COMPLETE:
            return 100.0
        return self.downloaded * 100.0 / self.size if self.size and self.size > 0 else 0.0

    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive()

    def to_dict(self):
        with self._lock:
            # only progress that is confirmed on disk is saved, so a crash or power cut
            # can never leave unwritten holes counted as downloaded
            segs = [[s.start, s.end, s.saved] for s in self.segments]
        status = PAUSED if self.status in (DOWNLOADING, VERIFYING) else self.status
        return {
            "id": self.id, "url": self.url, "folder": self.folder, "filename": self.filename,
            "name_locked": self.name_locked, "size": self.size, "resumable": self.resumable,
            "segments": segs, "status": status, "error": self.error, "added": self.added,
            "finished": self.finished, "referer": self.referer, "cookies": self.cookies,
            "user": self.user, "password": self.password, "checksum": self.checksum,
            "checksum_ok": self.checksum_ok, "description": self.description,
            "connections": self.connections, "limit_kb": self.limit_kb,
            "etag": self.etag, "last_modified": self.last_modified, "retryable": self.retryable,
        }

    def set_limit_kb(self, kb):
        self.limit_kb = max(0, int(kb))
        self.limiter.set_rate(self.limit_kb * 1024)

    # --------------------------------------------------------------- control
    def start(self):
        if self.running or self.status == COMPLETE:
            return
        self._stop.clear()
        self._fatal = None
        self.status = DOWNLOADING
        self.error = ""
        self.retryable = False
        self._thread = threading.Thread(target=self._run, daemon=True, name=f"dl-{self.id}")
        self._thread.start()

    def pause(self):
        self._stop.set()
        if self.status in (DOWNLOADING, QUEUED):
            self.status = PAUSED

    def wait(self, timeout=None):
        if self._thread:
            self._thread.join(timeout)

    def restart(self):
        """Throw away progress and download again from zero."""
        self.pause()
        self.wait(10)
        with self._lock:
            self.segments = []
        self.size = -1
        try:
            self.part_path.unlink()
        except OSError:
            pass
        self.status = STOPPED

    # ---------------------------------------------------------------- network
    def _session(self):
        s = requests.Session()
        st = self.settings
        s.headers["User-Agent"] = st["user_agent"] if st else "Xload/1.0"
        s.headers["Accept-Encoding"] = "identity"     # byte ranges must match the raw file
        if self.referer:
            s.headers["Referer"] = self.referer
        if self.cookies:
            s.headers["Cookie"] = self.cookies
        if self.user:
            s.auth = (self.user, self.password)
        if st and st["proxy"]:
            s.proxies = {"http": st["proxy"], "https": st["proxy"]}
        if st and not st["verify_ssl"]:
            s.verify = False
        adapter = requests.adapters.HTTPAdapter(pool_connections=4, pool_maxsize=64)
        s.mount("http://", adapter)
        s.mount("https://", adapter)
        return s

    def _timeout(self):
        return self.settings["timeout"] if self.settings else 30

    def _retries(self):
        return self.settings["retries"] if self.settings else 10

    def probe(self, session=None):
        """Find size, resume support, real file name and final URL."""
        s = session or self._session()
        r = s.get(self.url, headers={"Range": "bytes=0-0"}, stream=True,
                  timeout=self._timeout(), allow_redirects=True)
        if r.status_code == 403 and s.headers.get("Referer"):
            # some sites block a referer from another site (hotlink protection): try once without it
            r.close()
            s.headers.pop("Referer", None)
            r = s.get(self.url, headers={"Range": "bytes=0-0"}, stream=True,
                      timeout=self._timeout(), allow_redirects=True)
            if r.status_code < 400:
                self.referer = ""
        try:
            if r.status_code in FATAL_CODES or r.status_code >= 500:
                raise RuntimeError(f"Server answered HTTP {r.status_code}")
            if r.status_code == 206:
                cr = r.headers.get("Content-Range", "")
                m = re.search(r"/(\d+)", cr)
                self.size = int(m.group(1)) if m else -1
                self.resumable = self.size > 0
            else:
                cl = r.headers.get("Content-Length")
                self.size = int(cl) if cl and cl.isdigit() else -1
                self.resumable = False
            if r.headers.get("Content-Encoding", "identity").lower() not in ("identity", ""):
                self.resumable = False               # compressed by the server: ranges would not line up
            # remember the file's version, so a change on the server is noticed on resume
            self.etag = r.headers.get("ETag", "")
            self.last_modified = r.headers.get("Last-Modified", "")
            if not self.name_locked:
                name = name_from_disposition(r.headers.get("Content-Disposition"))
                if not name:
                    name = name_from_url(r.url)
                    ctype = r.headers.get("Content-Type", "").split(";")[0]
                    if "." not in name and ctype == "text/html":
                        name += ".html"
                self.filename = name
            return r.headers.get("Content-Type", "")
        finally:
            r.close()

    def _probe_with_retry(self, session):
        attempts = 0
        while True:
            try:
                ctype = self.probe(session)
                self.error = ""
                return ctype
            except requests.RequestException as e:
                attempts += 1
                if attempts > self._retries():
                    raise
                self.error = f"Connecting failed, retry {attempts}: {type(e).__name__}"
                if self._stop.wait(min(2 ** attempts, 30)):
                    return None

    # ------------------------------------------------------------- main loop
    def _plan(self):
        n = max(1, int(self.connections))
        if self.resumable and self.size > 0:
            n = max(1, min(n, self.size // MIN_SEGMENT or 1))
            step = self.size // n
            segs = []
            for i in range(n):
                start = i * step
                end = self.size - 1 if i == n - 1 else (i + 1) * step - 1
                segs.append(Segment(start, end))
            return segs
        return [Segment(0, self.size - 1 if self.size > 0 else None)]

    def _run(self):
        session = self._session()
        try:
            fresh = not self.segments
            if fresh or not self.resumable:
                self._probe_with_retry(session)
                if self._stop.is_set():
                    if self.status == DOWNLOADING:
                        self.status = PAUSED
                    return
                Path(self.folder).mkdir(parents=True, exist_ok=True)
                if fresh:
                    p = unique_path(self.path)
                    self.filename = p.name
                with self._lock:
                    self.segments = self._plan()
                self._check_disk()
                self._new_part_file()
            else:
                Path(self.folder).mkdir(parents=True, exist_ok=True)
                part_ok = (self.part_path.exists()
                           and (self.size <= 0 or self.part_path.stat().st_size == self.size))
                if not part_ok:
                    # part file missing or damaged: keep the plan, download every part again
                    self._new_part_file()
                    with self._lock:
                        for s in self.segments:
                            s.pos = s.saved = s.start
                self._check_disk()

            workers = []
            last_bytes, last_t = self.downloaded, time.monotonic()
            while True:
                with self._lock:
                    for s in self.segments:
                        if not s.active and not s.done:
                            if sum(1 for x in self.segments if x.active) >= self.connections:
                                break
                            s.active = True
                            used = {x.conn_no for x in self.segments if x.active and x is not s}
                            s.conn_no = next(i for i in range(1, 999) if i not in used)
                            t = threading.Thread(target=self._worker, args=(session, s), daemon=True)
                            workers.append(t)
                            t.start()
                    active = sum(1 for x in self.segments if x.active)
                    if (self.resumable and active < self.connections and not self._stop.is_set()
                            and not self._fatal):
                        self._split()

                if self._stop.wait(0.5):
                    break
                now = time.monotonic()
                got = self.downloaded
                inst = (got - last_bytes) / max(now - last_t, 1e-6)
                self.speed = inst if self.speed == 0 else self.speed * 0.7 + inst * 0.3
                last_bytes, last_t = got, now
                if self.size > 0 and self.speed > 1:
                    self.eta = (self.size - got) / self.speed
                with self._lock:
                    all_done = all(s.done for s in self.segments)
                    any_active = any(s.active for s in self.segments)
                if all_done:
                    break
                if self._fatal and not any_active:
                    break
                if not any_active and not all_done and self.segments and self.segments[-1].end is None:
                    break                              # unknown size stream ended

            self._stop.set()
            for t in workers:
                t.join(5)
            self.speed, self.eta = 0.0, None

            if self._fatal and not all(s.done for s in self.segments):
                self.status, self.error = ERROR, str(self._fatal)
                return
            if self.status == PAUSED or not all(s.done for s in self.segments):
                if self.status == DOWNLOADING:
                    self.status = PAUSED
                return
            self._finish()
        except Exception as e:                       # noqa: BLE001
            self.speed, self.eta = 0.0, None
            self.status, self.error = ERROR, str(e)
        finally:
            session.close()
            if self.status in (COMPLETE, ERROR) and self.on_finish:
                try:
                    self.on_finish(self)
                except Exception:                    # noqa: BLE001
                    pass

    def _new_part_file(self):
        with open(self.part_path, "wb") as f:
            if self.size > 0:
                _set_sparse(f)
                f.truncate(self.size)                # reserve the full length

    def _check_disk(self):
        """Stop early with a clear message instead of failing (or corrupting) halfway."""
        if self.size <= 0:
            return
        if self.size >= FOUR_GB and filesystem_of(self.folder).upper().startswith("FAT"):
            raise _Fatal(f"The drive of {self.folder} uses {filesystem_of(self.folder)}, which cannot hold "
                         "files of 4 GB or more. Choose a folder on an NTFS or exFAT drive.")
        need = self.size - self.downloaded + 64 * 1024 * 1024
        free = shutil.disk_usage(self.folder).free
        if free < need:
            raise _Fatal(f"Not enough free space: needs {human_size(need)}, "
                         f"{human_size(free)} free on that drive.")

    def _split(self):
        """Dynamic segmentation: give the second half of the biggest remainder to a new connection."""
        if any(not s.active and not s.done for s in self.segments):
            return                                   # parts still waiting for a connection
        best = max((s for s in self.segments if s.active and s.end is not None),
                   key=lambda s: s.remaining(), default=None)
        if not best or best.remaining() < 2 * MIN_SPLIT:
            return
        mid = best.pos + best.remaining() // 2
        new = Segment(mid, best.end)                 # its saved point starts at mid
        best.end = mid - 1
        self.segments.append(new)
        self.segments.sort(key=lambda s: s.start)

    def _worker(self, session, seg):
        attempts = 0
        try:
            while not self._stop.is_set() and not seg.done and not self._fatal:
                try:
                    progressed = self._fetch(session, seg)
                    if seg.done or (seg.end is None and progressed is None):
                        return
                    if progressed:
                        attempts = 0
                        continue
                    raise ConnectionError("connection closed early")
                except _Fatal as e:
                    self._fatal = e
                    return
                except _TooMany:
                    with self._lock:
                        others = sum(1 for x in self.segments if x.active and x is not seg)
                        if others:
                            # the server limits connections per user: work with fewer
                            self.connections = max(1, min(self.connections, others))
                            seg.state = "Waiting (server allows fewer connections)"
                            return
                    attempts += 1
                    seg.state = f"Retry {attempts}: server busy (HTTP 429)"
                    self._stop.wait(min(2 ** attempts, 30))
                except Exception as e:               # noqa: BLE001
                    attempts += 1
                    seg.state = f"Retry {attempts}: {str(e)[:60]}"
                    if attempts > self._retries():
                        self.retryable = True
                        self._fatal = RuntimeError(f"Failed after {attempts - 1} retries: {e}")
                        return
                    self._stop.wait(min(2 ** attempts, 30))
        finally:
            with self._lock:
                seg.active = False
                if seg.done:
                    seg.state = "Complete"
                elif self._fatal:
                    seg.state = "Failed"
                elif self._stop.is_set():
                    seg.state = "Paused"

    def _fetch(self, session, seg):
        """Download one range. Returns True if bytes arrived, None when an unknown-size stream ends."""
        headers = {}
        if self.resumable:
            headers["Range"] = f"bytes={seg.pos}-" + ("" if seg.end is None else str(seg.end))
            # If-Range: the server sends the range only if the file is still the same version
            if self.etag and not self.etag.startswith("W/"):
                headers["If-Range"] = self.etag
            elif self.last_modified:
                headers["If-Range"] = self.last_modified
        elif seg.pos != 0:
            with self._lock:
                seg.pos = seg.saved = 0              # cannot resume: start this file again
        seg.state = "Connecting..."
        r = session.get(self.url, headers=headers, stream=True, timeout=self._timeout())
        seg.state = "Receiving data..."
        try:
            if r.status_code in FATAL_CODES:
                raise _Fatal(f"Server answered HTTP {r.status_code} (link may have expired)")
            if r.status_code in (429, 503):
                raise _TooMany()
            if r.status_code >= 400:
                raise ConnectionError(f"HTTP {r.status_code}")
            if self.resumable and r.status_code != 206:
                if seg.pos == 0 and len(self.segments) == 1 and "If-Range" not in headers:
                    self.resumable = False
                else:
                    raise _Fatal("The file changed on the server (or the server stopped allowing resume). "
                                 "Use 'Restart from zero' to download the current version.")
            if self.resumable:
                self._check_range(r, seg)
            got_any = False
            with open(self.part_path, "r+b") as f:
                f.seek(seg.pos)
                last_sync = time.monotonic()
                try:
                    for chunk in r.iter_content(CHUNK):
                        if self._stop.is_set():
                            return got_any
                        if not chunk:
                            continue
                        with self._lock:
                            if seg.end is not None:
                                chunk = chunk[: seg.end - seg.pos + 1]
                            if chunk:
                                try:
                                    f.write(chunk)
                                except OSError as e:
                                    raise _Fatal(f"Could not write to the disk ({e}). "
                                                 "Free some space and resume.") from e
                                seg.pos += len(chunk)
                            stop_now = seg.done
                        got_any = True
                        if stop_now:
                            return True
                        if time.monotonic() - last_sync >= SYNC_EVERY:
                            self._sync(f, seg)
                            last_sync = time.monotonic()
                        self.limiter.consume(len(chunk))
                        self.global_limiter.consume(len(chunk))
                finally:
                    try:
                        self._sync(f, seg)           # whatever happens, make written bytes count
                    except OSError:
                        pass
            if seg.end is None:                      # unknown size: stream end means done
                with self._lock:
                    seg.end = seg.pos - 1
                    self.size = seg.pos
                return None
            return got_any
        finally:
            r.close()

    def _sync(self, f, seg):
        """Force written bytes onto the disk, then mark them as safely saved."""
        f.flush()
        os.fsync(f.fileno())
        with self._lock:
            seg.saved = seg.pos

    def _check_range(self, r, seg):
        """The server must send exactly the bytes we asked for, from the same file."""
        cr = r.headers.get("Content-Range", "")
        m = re.match(r"\s*bytes\s+(\d+)-(\d+)/(\d+|\*)", cr)
        if not m:
            raise ConnectionError(f"server sent no valid Content-Range ({cr!r})")
        start, total = int(m.group(1)), m.group(3)
        if start != seg.pos:
            raise ConnectionError(f"server sent bytes from {start}, expected {seg.pos}")
        if total != "*" and self.size > 0 and int(total) != self.size:
            raise _Fatal(f"The file size on the server changed ({human_size(int(total))} instead of "
                         f"{human_size(self.size)}). Use 'Restart from zero'.")
        etag = r.headers.get("ETag", "")
        if self.etag and etag and not self.etag.startswith("W/") and etag != self.etag:
            raise _Fatal("The file changed on the server since the download started. "
                         "Use 'Restart from zero' to download the current version.")
        enc = r.headers.get("Content-Encoding", "identity").lower()
        if enc not in ("identity", ""):
            raise _Fatal(f"The server compressed a part ({enc}); it cannot be resumed safely. "
                         "Use 'Restart from zero'.")

    def _finish(self):
        # 1. every byte of the file must be covered by a finished part, with no gaps or overlaps
        if self.size > 0:
            segs = sorted(self.segments, key=lambda s: s.start)
            expect = 0
            for s in segs:
                if s.start != expect or not s.done or s.saved <= s.end:
                    with self._lock:
                        s.pos = s.saved              # resume will fetch the unconfirmed bytes again
                    raise RuntimeError(f"Internal check failed near byte {expect}; "
                                       "resume to fetch the missing part")
                expect = s.end + 1
            if expect != self.size:
                raise RuntimeError("Internal check failed at the end of the file; resume to finish")
            real = self.part_path.stat().st_size
            if real > self.size:
                with open(self.part_path, "r+b") as f:
                    f.truncate(self.size)
            elif real < self.size:
                raise RuntimeError("The part file is shorter than expected; use 'Restart from zero'")
        # 2. optional checksum given by the user
        if self.checksum and ":" in self.checksum:
            self.status = VERIFYING
            algo, expected = self.checksum.split(":", 1)
            h = hashlib.new(algo.strip().lower())
            total = max(self.part_path.stat().st_size, 1)
            done = 0
            with open(self.part_path, "rb") as f:
                for block in iter(lambda: f.read(4 * 1024 * 1024), b""):
                    h.update(block)
                    done += len(block)
                    self.verify_progress = done * 100.0 / total
            self.checksum_ok = h.hexdigest().lower() == expected.strip().lower()
            if not self.checksum_ok:
                # keep the .xload file so nothing wrong gets its final name
                self.status = ERROR
                self.error = ("Checksum does not match: the file is damaged or not the expected one. "
                              "Use 'Restart from zero'.")
                return
        target = self.path
        if target.exists():
            target = unique_path(target)
            self.filename = target.name
        os.replace(self.part_path, target)
        self.finished = time.time()
        self.status = COMPLETE


class _Fatal(Exception):
    pass


class _TooMany(Exception):
    pass
