"""Local web UI and JSON API. Binds to 127.0.0.1 only.

Endpoints (all JSON unless noted):
  GET  /                        the explorer UI (HTML)
  GET  /api/report              the full report (schema storagelens.report/1)
  GET  /api/summary             summary + metrics only
  GET  /api/recommendations     recommendations only
  GET  /api/health              health section only
  GET  /api/node?path=/abs/path one subtree of the report's tree
  GET  /api/status              whether a scan is running, and its progress
  POST /api/scan                {"root": "~", "health": true, "deep": false} starts a rescan
  POST /api/cleanup-script      {"ids": ["npm-cache", ...]} returns a bash script (text/plain)
  GET  /metrics                 Prometheus text format
  GET  /api/schema              the JSON Schema of the report
  POST /api/shutdown            stops the server (used by the app's Quit button)
"""

import json
import os
import socket
import threading
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .health import run_health
from .report import build_report, cleanup_script, prometheus_text
from .scan import scan

HERE = os.path.dirname(os.path.abspath(__file__))


class State:
    def __init__(self, report=None, root="~"):
        self.report = report
        self.root = root
        self.lock = threading.Lock()
        self.status = {"running": False, "files": 0, "dirs": 0, "current": None, "error": None}

    def rescan(self, root, health=True, deep=False):
        def progress(files, dirs, path):
            self.status.update(files=files, dirs=dirs, current=path)

        def job():
            try:
                res = scan(root, progress=progress)
                h = run_health(deep=deep) if health else None
                rep = build_report(res, h)
                with self.lock:
                    self.report = rep
                self.status.update(running=False, error=None)
            except Exception as exc:  # report it, keep serving
                self.status.update(running=False, error=repr(exc))

        if self.status["running"]:
            return False
        self.status.update(running=True, files=0, dirs=0, current=root, error=None)
        threading.Thread(target=job, daemon=True).start()
        return True


def _find(node, path):
    if node.get("path") == path and node.get("kind") != "aggregate":
        return node
    for c in node.get("children", []):
        if path == c.get("path") or path.startswith(c.get("path", "") + "/"):
            hit = _find(c, path)
            if hit:
                return hit
    return None


def make_handler(state: State):
    class H(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def _send(self, code, body, ctype="application/json"):
            if not isinstance(body, (bytes, bytearray)):
                body = (json.dumps(body, indent=1) if ctype == "application/json" else body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _need_report(self):
            if state.report is None:
                self._send(409, {"error": "no report yet", "status": state.status})
                return None
            return state.report

        def do_GET(self):
            u = urlparse(self.path)
            p = u.path
            if p in ("/", "/index.html"):
                with open(os.path.join(HERE, "ui", "index.html"), "rb") as fh:
                    return self._send(200, fh.read(), "text/html")
            if p in ("/icon.png", "/favicon.ico"):
                with open(os.path.join(HERE, "ui", "icon.png"), "rb") as fh:
                    return self._send(200, fh.read(), "image/png")
            if p == "/api/status":
                return self._send(200, state.status)
            if p == "/api/schema":
                with open(os.path.join(HERE, "report.schema.json"), "rb") as fh:
                    return self._send(200, fh.read())
            rep = self._need_report()
            if rep is None:
                return
            if p == "/api/report":
                return self._send(200, rep)
            if p == "/api/summary":
                return self._send(200, {"summary": rep["summary"], "metrics": rep["metrics"],
                                        "generated_at": rep["generated_at"]})
            if p == "/api/recommendations":
                return self._send(200, rep["recommendations"])
            if p == "/api/health":
                return self._send(200, rep.get("health") or {"overall": "not_run"})
            if p == "/api/node":
                want = parse_qs(u.query).get("path", [""])[0]
                hit = _find(rep["tree"], want)
                return self._send(200 if hit else 404, hit or {"error": "not in report tree", "path": want})
            if p == "/metrics":
                return self._send(200, prometheus_text(rep["metrics"]), "text/plain")
            return self._send(404, {"error": "unknown endpoint"})

        def do_POST(self):
            # Refuse cross-site requests from web pages: only same-origin or no Origin.
            origin = self.headers.get("Origin")
            if origin and not origin.startswith(("http://127.0.0.1", "http://localhost")):
                return self._send(403, {"error": "cross-origin request refused"})
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                return self._send(400, {"error": "body must be JSON"})
            p = urlparse(self.path).path
            if p == "/api/scan":
                started = state.rescan(body.get("root") or state.root,
                                       health=body.get("health", True), deep=body.get("deep", False))
                return self._send(202 if started else 409, {"started": started, "status": state.status})
            if p == "/api/shutdown":
                self._send(200, {"stopping": True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            if p == "/api/cleanup-script":
                rep = self._need_report()
                if rep is None:
                    return
                return self._send(200, cleanup_script(rep, body.get("ids", [])), "text/plain")
            return self._send(404, {"error": "unknown endpoint"})

    return H


def already_running(port: int) -> bool:
    """True if a StorageLens server already answers on this port."""
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/api/status" % port, timeout=1) as r:
            return "running" in json.loads(r.read() or b"{}")
    except Exception:
        return False


def port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


def serve(state: State, port: int = 8765, open_browser: bool = False):
    url = "http://127.0.0.1:%d/" % port
    if not port_free(port):
        if already_running(port):
            print("StorageLens is already running: %s" % url, flush=True)
            if open_browser:
                webbrowser.open(url)
            return
        raise SystemExit("port %d is in use by another program; pass --port" % port)
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(state))
    print("StorageLens UI: %s   (Ctrl-C to stop)" % url, flush=True)
    if open_browser:
        threading.Timer(0.5, webbrowser.open, args=(url,)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
