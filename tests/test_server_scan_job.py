import http.client
import io
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from o_drive import disks as disks_module
from o_drive import index
from o_drive.scan import scan
from o_drive.sizes import format_size


def _server_module():
    from o_drive import server
    return server


class _FakeSocket:
    """An in-memory connection, so requests need no network access."""

    def __init__(self, data):
        self._data = io.BytesIO(data)
        self.sent = bytearray()

    def makefile(self, mode, *unused_args, **unused_kwargs):
        if "r" in mode:
            return self._data
        return _Writer(self.sent)

    def sendall(self, data):
        self.sent += data

    def send(self, data):
        self.sent += data
        return len(data)

    def settimeout(self, *unused):
        pass

    def setsockopt(self, *unused):
        pass

    def getpeername(self):
        return ("127.0.0.1", 50000)

    def fileno(self):
        return -1

    def shutdown(self, *unused):
        pass

    def close(self):
        pass


class _Writer(io.RawIOBase):
    def __init__(self, sink):
        self.sink = sink

    def writable(self):
        return True

    def write(self, data):
        self.sink += data
        return len(data)


class _Reply:
    def __init__(self, raw):
        self.raw = io.BytesIO(bytes(raw))

    def makefile(self, *unused_args, **unused_kwargs):
        return self.raw


class _Running:
    """Hands requests made by make_server's server to its handler, in memory."""

    def __init__(self, server):
        self.server = server

    def request(self, method, path, headers=None):
        lines = ["%s %s HTTP/1.1" % (method, path), "Host: 127.0.0.1", "Connection: close", "Content-Length: 0"]
        lines += ["%s: %s" % item for item in (headers or {}).items()]
        connection = _FakeSocket(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
        self.server.finish_request(connection, ("127.0.0.1", 50000))
        response = http.client.HTTPResponse(_Reply(connection.sent), method=method)
        response.begin()
        return response.status, response.getheader("Content-Type", ""), response.read()

    def json(self, method, path, headers=None):
        status, ctype, body = self.request(method, path, headers)
        self_check_json_type(ctype)
        return status, json.loads(body.decode("utf-8"))

    def close(self):
        self.server.server_close()


def self_check_json_type(ctype):
    normalised = ctype.replace(" ", "").lower()
    if normalised != "application/json;charset=utf-8":
        raise AssertionError("API content type is %r, expected application/json; charset=utf-8" % ctype)


def _sparse(path, size):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as handle:
        handle.truncate(size)


TOKEN = "scan-job-" + "Kx9" * 11
STAMP = 1_766_000_000.0


class ScanJobTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.home = self.base / "home"
        self.tree = self.base / "scan me"
        self.tree.mkdir()
        self.home.mkdir()
        _sparse(self.tree / "docs" / "report.pdf", 1_200_000)
        _sparse(self.tree / "docs" / "notes.txt", 333)
        _sparse(self.tree / "media" / "film.mkv", 7_000_000)
        _sparse(self.tree / "solo.bin", 1)
        self.expected_files = 4
        self.expected_bytes = 8_200_334
        self.index_path = self.base / "data" / "index.db"
        self.servers = []
        self.release = threading.Event()
        self.addCleanup(self.release.set)

    def tearDown(self):
        self.release.set()
        for running in self.servers:
            running.close()
        self.temporary.cleanup()

    def _start(self, scan_paths, device="job-host", clock=lambda: STAMP):
        server = _server_module().make_server(
            self.index_path, home=str(self.home), scan_paths=[str(p) for p in scan_paths],
            device=device, token=TOKEN, clock=clock,
        )
        running = _Running(server)
        self.servers.append(running)
        return running

    def _auth(self):
        return {"Authorization": "Bearer " + TOKEN}

    def _status(self, running):
        status, body = running.json("GET", "/api/scan", self._auth())
        self.assertEqual(status, 200)
        for key in ("state", "files", "bytes", "bytes_text", "current", "started_at", "finished_at", "error"):
            self.assertIn(key, body)
        self.assertIn(body["state"], ("idle", "running", "done", "failed"))
        return body

    def _wait(self, running, condition, seconds=20):
        deadline = time.monotonic() + seconds
        while True:
            body = self._status(running)
            if condition(body):
                return body
            if time.monotonic() > deadline:
                self.fail("scan status never reached the expected state: %r" % body)
            time.sleep(0.02)

    def _snapshot(self):
        result = {}
        for path in sorted(self.base.rglob("*")):
            relative = str(path.relative_to(self.base))
            if relative == "data" or relative.startswith(os.path.join("data", "")):
                continue
            info = path.lstat()
            result[relative] = (path.is_dir(), info.st_size, info.st_mtime_ns)
        return result

    def test_scan_runs_in_background_reports_progress_and_updates_summary(self):
        running = self._start([self.tree])
        before = self._snapshot()
        idle = self._status(running)
        self.assertEqual(idle["state"], "idle")
        status, body = running.json("GET", "/api/summary", self._auth())
        self.assertEqual(body, {"devices": []})

        real = disks_module.filesystems

        def held(paths):
            self.release.wait(30)
            return real(paths)

        with patch("o_drive.disks.filesystems", side_effect=held):
            status, started = running.json("POST", "/api/scan", self._auth())
            self.assertEqual(status, 202)
            self.assertIn(started["state"], ("running", "done"))
            progress = self._wait(running, lambda b: b["state"] == "running" and b["files"] == self.expected_files)
            self.assertEqual(progress["bytes"], self.expected_bytes)
            self.assertEqual(progress["bytes_text"], format_size(self.expected_bytes))
            self.assertIsInstance(progress["current"], str)
            self.assertTrue(progress["current"].startswith(str(self.tree) + os.sep), progress["current"])
            self.assertIsNone(progress["error"])

            status, refused = running.json("POST", "/api/scan", self._auth())
            self.assertEqual(status, 409)
            self.assertIsInstance(refused.get("error"), str)
            self.assertTrue(refused["error"].strip())
            self.assertEqual(self._status(running)["state"], "running")
            self.release.set()
            done = self._wait(running, lambda b: b["state"] != "running")

        self.assertEqual(done["state"], "done")
        self.assertEqual(done["files"], self.expected_files)
        self.assertEqual(done["bytes"], self.expected_bytes)
        self.assertEqual(done["bytes_text"], format_size(self.expected_bytes))
        self.assertIsNone(done["error"])
        self.assertIsNotNone(done["finished_at"])

        status, summary = running.json("GET", "/api/summary", self._auth())
        self.assertEqual(status, 200)
        self.assertEqual([d["device"] for d in summary["devices"]], ["job-host"])
        scanned = summary["devices"][0]["scan"]
        self.assertEqual(scanned["files"], self.expected_files)
        self.assertEqual(scanned["bytes"], self.expected_bytes)
        self.assertEqual(scanned["started_at"], STAMP)
        self.assertEqual(scanned["duration_seconds"], 0)
        self.assertEqual(scanned["roots"], [str(self.tree)])
        self.assertEqual(
            [(f["path"], f["bytes"]) for f in summary["devices"][0]["folders"]],
            [(str(self.tree / "media"), 7_000_000), (str(self.tree / "docs"), 1_200_333)],
        )
        conn = index.open_index(self.index_path)
        try:
            self.assertEqual(index.latest_scan(conn, "job-host")["files"], self.expected_files)
        finally:
            conn.close()
        self.assertEqual(self._snapshot(), before)
        for name in os.listdir(self.index_path.parent):
            self.assertTrue(name.startswith("index.db"), name)

        # A finished scan does not block the next one.
        (self.tree / "docs" / "notes.txt").unlink()
        status, again = running.json("POST", "/api/scan", self._auth())
        self.assertEqual(status, 202)
        finished = self._wait(running, lambda b: b["state"] in ("done", "failed"))
        self.assertEqual(finished["state"], "done")
        self.assertEqual(finished["files"], self.expected_files - 1)
        self.assertEqual(finished["bytes"], self.expected_bytes - 333)

    def test_failed_scan_keeps_the_previous_scan(self):
        conn = index.open_index(self.index_path)
        try:
            previous = scan(conn, [self.tree], device="kept-host", clock=iter((1_600_000_000.0, 1_600_000_004.0)).__next__)
            previous_folders = index.folders(conn, "kept-host")
        finally:
            conn.close()
        missing = self.base / "unplugged drive"
        running = self._start([self.tree, missing], device="kept-host")
        status, unused = running.json("POST", "/api/scan", self._auth())
        self.assertEqual(status, 202)
        failed = self._wait(running, lambda b: b["state"] not in ("idle", "running"))
        self.assertEqual(failed["state"], "failed")
        self.assertIsInstance(failed["error"], str)
        self.assertIn(str(missing), failed["error"])
        self.assertIn("scan", failed["error"].lower())

        conn = index.open_index(self.index_path)
        try:
            self.assertEqual(index.latest_scan(conn, "kept-host"), previous)
            self.assertEqual(index.folders(conn, "kept-host"), previous_folders)
        finally:
            conn.close()
        status, summary = running.json("GET", "/api/summary", self._auth())
        self.assertEqual(status, 200)
        kept = summary["devices"][0]
        self.assertEqual(kept["device"], "kept-host")
        self.assertEqual(kept["scan"]["started_at"], 1_600_000_000.0)
        self.assertEqual(kept["scan"]["duration_seconds"], 4.0)
        self.assertEqual(kept["scan"]["files"], previous["files"])

        # Failure is not "running": the user can press Scan again.
        status, retried = running.json("POST", "/api/scan?token=" + TOKEN)
        self.assertEqual(status, 202)
        self.assertIn(retried["state"], ("running", "failed"))
        self.assertEqual(self._wait(running, lambda b: b["state"] != "running")["state"], "failed")

    def test_scan_status_requires_the_token(self):
        running = self._start([self.tree])
        for method in ("GET", "POST"):
            status, body = running.json(method, "/api/scan")
            self.assertEqual(status, 401)
            self.assertIn("error", body)
        self.assertEqual(self._status(running)["state"], "idle")
        if self.index_path.exists():
            conn = index.open_index(self.index_path)
            try:
                self.assertIsNone(index.latest_scan(conn, "job-host"))
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
