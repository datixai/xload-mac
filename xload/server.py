"""Small local HTTP server so the Xload browser extension can hand links to the app.

It listens on 127.0.0.1 only. POST requests must carry the X-Xload header and a
JSON body, which a normal web page cannot send cross-site without a CORS
preflight that this server never approves.
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def start_server(manager, port):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _reply(self, code, obj):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _host_ok(self):
            # Blocks DNS rebinding: a web page on another name cannot pass this.
            return self.headers.get("Host", "") in (f"127.0.0.1:{port}", f"localhost:{port}")

        def do_GET(self):
            if not self._host_ok():
                return self._reply(403, {"ok": False})
            if self.path == "/ping":
                self._reply(200, {"app": "Xload", "ok": True})
            else:
                self._reply(404, {"ok": False})

        def do_OPTIONS(self):
            self._reply(403, {"ok": False})

        def do_POST(self):
            if not self._host_ok() or self.headers.get("X-Xload") != "1" or self.path not in ("/add", "/show"):
                return self._reply(403, {"ok": False})
            if self.path == "/show":
                manager.events.put(("show", None))
                return self._reply(200, {"ok": True})
            try:
                n = min(int(self.headers.get("Content-Length", 0)), 1_000_000)
                data = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                return self._reply(400, {"ok": False})
            items = data.get("items") or [data]
            urls = [i for i in items if str(i.get("url", "")).startswith(("http://", "https://"))]
            if not urls:
                return self._reply(400, {"ok": False, "error": "no http(s) url"})
            manager.events.put(("add", urls))
            self._reply(200, {"ok": True, "count": len(urls)})

    try:
        srv = ThreadingHTTPServer(("127.0.0.1", int(port)), Handler)
    except OSError:
        return None
    threading.Thread(target=srv.serve_forever, daemon=True, name="browser-bridge").start()
    return srv
