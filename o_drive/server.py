"""The local web server: a token-protected JSON API plus the static page."""

import hmac
import http.server
import json
import pathlib
import secrets
import threading
import time
import urllib.parse

from . import flags, index, scan as scan_mod
from .sizes import format_size

WEB_DIR = pathlib.Path(__file__).resolve().parent / "web"
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
}
UNAUTHORIZED = ("Missing or wrong access token. Open the address printed by `o_drive serve` "
                "in your terminal, which includes the access token.")


class ScanJob:
    """State of the background scan, shared between request threads."""

    def __init__(self):
        self.lock = threading.Lock()
        self.state = {"state": "idle", "files": 0, "bytes": 0, "bytes_text": format_size(0),
                      "current": "", "started_at": None, "finished_at": None, "error": None}

    def snapshot(self):
        with self.lock:
            return dict(self.state)

    def update(self, **kw):
        with self.lock:
            self.state.update(kw)
            self.state["bytes_text"] = format_size(self.state["bytes"])


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    # -- helpers
    def _send(self, status, body, ctype):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status, obj):
        self._send(status, json.dumps(obj).encode("utf-8"), "application/json; charset=utf-8")

    def _error(self, status, msg):
        self._json(status, {"error": msg})

    def _authorized(self, query):
        given = None
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            given = auth[7:]
        elif "token" in query:
            given = query["token"][0]
        if given is None:
            return False
        return hmac.compare_digest(given.encode("utf-8"), self.server.token.encode("utf-8"))

    def _conn(self):
        path = self.server.index_path
        if not pathlib.Path(path).is_file():
            return None
        return index.open_index(path)

    def _route(self, method):
        parts = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(parts.query)
        path = parts.path
        if path.startswith("/api/"):
            if not self._authorized(query):
                return self._error(401, UNAUTHORIZED)
            if path == "/api/summary" and method == "GET":
                return self._summary()
            if path == "/api/folders" and method == "GET":
                return self._folders(query)
            if path == "/api/scan" and method == "GET":
                return self._json(200, self.server.job.snapshot())
            if path == "/api/scan" and method == "POST":
                return self._start_scan()
            return self._error(404, "Unknown API path %s. Check the address and try again." % path)
        if method != "GET":
            return self._error(404, "Not found.")
        return self._static(path)

    def do_GET(self):
        self._route("GET")

    def do_POST(self):
        self._route("POST")

    # -- endpoints
    def _summary(self):
        conn = self._conn()
        if conn is None:
            return self._json(200, {"devices": []})
        home = self.server.home
        try:
            out = []
            for device in index.devices(conn):
                scan = index.latest_scan(conn, device)
                items = flags.flagged(conn, device, home=home)
                groups = flags.by_reason(items)
                for g in groups:
                    g["bytes_text"] = format_size(g["bytes"])
                    for b in g["biggest"]:
                        b["bytes_text"] = format_size(b["bytes"])
                total = sum(i["bytes"] for i in items)
                out.append({
                    "device": device,
                    "scan": {
                        "started_at": scan["started_at"],
                        "duration_seconds": scan["duration_seconds"],
                        "files": scan["files"],
                        "bytes": scan["bytes"],
                        "bytes_text": format_size(scan["bytes"]),
                        "unreadable_dirs": scan["unreadable_dirs"],
                        "roots": scan["roots"],
                    },
                    "disks": [dict(d, size_text=format_size(d["size"]), used_text=format_size(d["used"]),
                                   free_text=format_size(d["free"])) for d in index.disks(conn, device)],
                    "folders": _folder_list(index.folders(conn, device, limit=20)),
                    "flagged": {"total": total, "total_text": format_size(total), "groups": groups},
                })
        finally:
            conn.close()
        self._json(200, {"devices": out})

    def _folders(self, query):
        for name in ("device", "path"):
            if not query.get(name) or not query[name][0]:
                return self._error(400, "Missing parameter: %s. Add %s=... to the address." % (name, name))
        device, path = query["device"][0], query["path"][0]
        conn = self._conn()
        try:
            if conn is None or index.latest_scan(conn, device) is None:
                return self._error(404, "No scan for device %s. Run a scan first." % device)
            rows = index.folders(conn, device, parent=path, limit=20)
        finally:
            if conn is not None:
                conn.close()
        self._json(200, {"device": device, "path": path, "folders": _folder_list(rows)})

    def _start_scan(self):
        srv = self.server
        job = srv.job
        with job.lock:
            if job.state["state"] == "running":
                return self._error(409, "A scan is already running. Wait for it to finish.")
            job.state.update(state="running", files=0, bytes=0, bytes_text=format_size(0), current="",
                             started_at=srv.clock(), finished_at=None, error=None)
            snap = dict(job.state)
        threading.Thread(target=_run_scan, args=(srv,), daemon=True).start()
        self._json(202, snap)

    def _static(self, path):
        name = "index.html" if path == "/" else path[1:]
        if not name or ".." in name or "/" in name or "\\" in name or "\0" in name:
            return self._error(404, "Not found.")
        file = WEB_DIR / name
        if not file.is_file():
            return self._error(404, "Not found.")
        ctype = CONTENT_TYPES.get(file.suffix.lower(), "application/octet-stream")
        try:
            body = file.read_bytes()
        except OSError:
            return self._error(404, "Not found.")
        self._send(200, body, ctype)


def _folder_list(rows):
    return [{"path": p, "bytes": b, "bytes_text": format_size(b)} for p, b in rows]


def _run_scan(srv):
    job = srv.job

    def progress(files, size, current):
        job.update(files=files, bytes=size, current=current)

    conn = None
    try:
        conn = index.open_index(srv.index_path)
        rec = scan_mod.scan(conn, srv.scan_paths, device=srv.device, clock=srv.clock, progress=progress)
        job.update(state="done", files=rec["files"], bytes=rec["bytes"], finished_at=srv.clock())
    except Exception as e:
        job.update(state="failed", finished_at=srv.clock(),
                   error="Scan failed: %s. The previous scan is kept. Check the folder and press Scan again." % e)
    finally:
        if conn is not None:
            conn.close()


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True


def make_server(index_path, *, home, scan_paths, device, port=0, token=None, clock=time.time):
    srv = Server(("127.0.0.1", port), Handler)
    srv.token = token if token is not None else secrets.token_urlsafe(32)
    srv.index_path = index_path
    srv.home = home
    srv.scan_paths = list(scan_paths)
    srv.device = device
    srv.clock = clock
    srv.job = ScanJob()
    return srv
