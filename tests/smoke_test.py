"""Smoke test for Xload on any OS: multi-connection download, pause/resume, checksum, GUI start.

Run from the repository root:  python tests/smoke_test.py
On Linux CI it runs under xvfb-run so the window can open without a screen.
"""
import hashlib
import http.server
import os
import random
import re
import sys
import tempfile
import threading
import time
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="xload-test-"))
# keep the test away from the real settings and download list
os.environ["APPDATA"] = str(TMP / "appdata")
os.environ["XDG_CONFIG_HOME"] = str(TMP / "config")
if sys.platform == "darwin":
    os.environ["HOME"] = str(TMP / "home")
    (TMP / "home").mkdir()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

random.seed(7)
DATA = random.randbytes(6 * 1024 * 1024)


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        start, end, code = 0, len(DATA) - 1, 200
        m = re.match(r"bytes=(\d+)-(\d*)", self.headers.get("Range", ""))
        if m:
            start, end, code = int(m.group(1)), int(m.group(2) or len(DATA) - 1), 206
        self.send_response(code)
        self.send_header("ETag", '"v1"')
        self.send_header("Accept-Ranges", "bytes")
        if code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(DATA)}")
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        pos = start
        try:
            while pos <= end:
                chunk = DATA[pos:min(pos + 16384, end + 1)]
                self.wfile.write(chunk)
                pos += len(chunk)
                time.sleep(0.05)
        except OSError:
            pass


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        pass                                         # dropped connections are expected (pause)


srv = Server(("127.0.0.1", 0), Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{srv.server_address[1]}/test-file.bin"
failures = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))
    if not ok:
        failures.append(name)


from xload.engine import COMPLETE, Download  # noqa: E402

# 1. multi-connection download with pause and resume
d = Download(URL, str(TMP / "dl"), connections=6)
d.start()
time.sleep(0.6)
d.pause()
d.wait(10)
check("pause works", d.status == "Paused", d.status)
d.start()
d.wait(120)
same = d.path.exists() and hashlib.sha256(d.path.read_bytes()).digest() == hashlib.sha256(DATA).digest()
check("download completes", d.status == COMPLETE, d.error)
check("file identical to original", same)
check("used several connections", len(d.segments) >= 2, f"{len(d.segments)} parts")

# 2. checksum verification
good = "sha256:" + hashlib.sha256(DATA).hexdigest()
d2 = Download(URL, str(TMP / "dl"), "checked.bin", checksum=good)
d2.start()
d2.wait(120)
check("checksum verified", d2.status == COMPLETE and d2.checksum_ok is True, d2.error)

# 3. drive type detection does not crash
from xload.engine import filesystem_of  # noqa: E402
fs = filesystem_of(str(TMP))
check("drive type detected", isinstance(fs, str), fs or "unknown")

# 4. the window opens and closes
try:
    from xload import gui
    from xload.manager import Manager

    mgr = Manager()
    app = gui.App(mgr)
    app.root.after(1500, lambda: app.quit(confirm=False))
    app.run()
    check("window opens and closes", True)
except Exception as e:                               # noqa: BLE001
    check("window opens and closes", False, repr(e))

# security: file names cannot leave the download folder, bridge refuses other hosts
from xload.engine import Download as _D
d = _D("http://x/y", str(TMP), filename="..\..\Startup\evil.bat")
check("unsafe file name is cleaned", Path(d.path).parent == TMP, d.filename)
import http.client, json as _json, queue as _queue
from xload.server import start_server
class _M:
    events = _queue.Queue()
bsrv = start_server(_M(), 18771)
def _post(host):
    c = http.client.HTTPConnection("127.0.0.1", 18771, timeout=5)
    c.request("POST", "/add", _json.dumps({"url": "http://x/a.zip"}),
              {"Host": host, "X-Xload": "1", "Content-Type": "application/json"})
    return c.getresponse().status
check("bridge accepts 127.0.0.1", _post("127.0.0.1:18771") == 200)
check("bridge refuses other host (DNS rebinding)", _post("evil.example:18771") == 403)
bsrv.shutdown()

srv.shutdown()
print("\nAll passed" if not failures else f"\n{len(failures)} failed: {failures}")
sys.exit(1 if failures else 0)
