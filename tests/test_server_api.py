import http.client
import io
import http.server
import json
import os
import secrets
import shutil
import socket
import tempfile
import unittest
import urllib.parse
from pathlib import Path

from o_drive import flags, index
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


class MakeServerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.home = self.base / "home"
        self.home.mkdir()

    def tearDown(self):
        self.temporary.cleanup()

    def _make(self, **kwargs):
        arguments = dict(home=str(self.home), scan_paths=[str(self.home)], device="maker")
        arguments.update(kwargs)
        server = _server_module().make_server(self.base / "data" / "index.db", **arguments)
        self.addCleanup(server.server_close)
        return server

    def test_binds_loopback_on_a_free_port_with_random_distinct_tokens(self):
        first = self._make()
        second = self._make()
        self.assertIsInstance(first, http.server.ThreadingHTTPServer)
        self.assertEqual(first.server_address[0], "127.0.0.1")
        self.assertEqual(second.server_address[0], "127.0.0.1")
        self.assertNotEqual(first.server_address[1], 0)
        self.assertNotEqual(first.server_address[1], second.server_address[1])
        for server in (first, second):
            self.assertIsInstance(server.token, str)
            self.assertGreaterEqual(len(server.token), 32)
        self.assertNotEqual(first.token, second.token)
        third = self._make()
        self.assertNotIn(third.token, (first.token, second.token))

    def test_given_token_and_port_are_used(self):
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        chosen = "fixed-token-" + "Q7" * 15
        server = self._make(port=port, token=chosen)
        self.assertEqual(server.server_address, ("127.0.0.1", port))
        self.assertEqual(server.token, chosen)

    def test_making_a_server_creates_no_files_outside_the_index(self):
        (self.home / "keep.txt").write_bytes(b"k" * 12)
        before = sorted(str(p.relative_to(self.base)) for p in self.base.rglob("*"))
        server = self._make()
        server.server_close()
        after = sorted(str(p.relative_to(self.base)) for p in self.base.rglob("*"))
        extra = [p for p in after if p not in before]
        for path in extra:
            self.assertTrue(path == "data" or path.startswith(os.path.join("data", "index.db")), path)
        self.assertEqual([p for p in before if p not in after], [])


class ApiTests(unittest.TestCase):
    TOKEN = "acceptance-" + "Zr4" * 12

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.home = self.base / "home dir"
        self.home.mkdir()
        # 23 top-level folders with distinct sizes so only 20 are shown.
        for number in range(23):
            _sparse(self.home / ("project-%02d" % number) / "blob.bin", 3_000 + number * 997_001)
        (self.home / "loose.txt").write_bytes(b"l" * 5)
        self.odd = self.home / "a b&c=d"
        for number in range(22):
            _sparse(self.odd / ("child-%02d" % number) / "x.dat", 700 + (number * 37_123) % 50_000)
        _sparse(self.odd / "child-00" / "grand" / "deep.dat", 999)
        (self.home / ".cache" / "app").mkdir(parents=True)
        (self.home / ".cache" / "app" / "c.bin").write_bytes(b"c" * 1_234)
        _sparse(self.home / "work" / "node_modules" / "lib" / "m.js", 2_500_000)
        _sparse(self.home / "tool" / "pyproject.toml", 40)
        _sparse(self.home / "tool" / "dist" / "w.whl", 777)
        _sparse(self.home / "tool" / "build" / "o.o", 1_000)
        self.phone = self.base / "phone"
        _sparse(self.phone / "DCIM" / "img.jpg", 4_400_000)
        _sparse(self.phone / "Music" / "song.mp3", 999)
        self.index_path = self.base / "data" / "index.db"
        conn = index.open_index(self.index_path)
        try:
            self.laptop = scan(conn, [self.home], device="laptop-x", clock=iter((1_700_000_100.5, 1_700_000_103.25)).__next__)
            self.tablet = scan(conn, [self.phone], device="tablet-y", clock=iter((1_710_000_000.0, 1_710_000_009.0)).__next__)
        finally:
            conn.close()
        self.running = None

    def tearDown(self):
        if self.running:
            self.running.close()
        self.temporary.cleanup()

    def _start(self, index_path=None, token=TOKEN):
        server = _server_module().make_server(
            str(index_path or self.index_path), home=str(self.home), scan_paths=[str(self.home)],
            device="laptop-x", token=token,
        )
        self.running = _Running(server)
        return self.running

    def _auth(self):
        return {"Authorization": "Bearer " + self.TOKEN}

    def _expected_device(self, conn, device):
        latest = index.latest_scan(conn, device)
        items = flags.flagged(conn, device, home=str(self.home))
        groups = []
        for group in flags.by_reason(items):
            group = dict(group)
            group["bytes_text"] = format_size(group["bytes"])
            group["biggest"] = [dict(item, bytes_text=format_size(item["bytes"])) for item in group["biggest"]]
            groups.append(group)
        total = sum(item["bytes"] for item in items)
        return {
            "device": device,
            "scan": {
                "started_at": latest["started_at"],
                "duration_seconds": latest["duration_seconds"],
                "files": latest["files"],
                "bytes": latest["bytes"],
                "bytes_text": format_size(latest["bytes"]),
                "unreadable_dirs": latest["unreadable_dirs"],
                "roots": latest["roots"],
            },
            "disks": [
                {
                    "mount": d["mount"], "size": d["size"], "used": d["used"], "free": d["free"],
                    "size_text": format_size(d["size"]), "used_text": format_size(d["used"]),
                    "free_text": format_size(d["free"]),
                }
                for d in index.disks(conn, device)
            ],
            "folders": [
                {"path": p, "bytes": b, "bytes_text": format_size(b)} for p, b in index.folders(conn, device, limit=20)
            ],
            "flagged": {"total": total, "total_text": format_size(total), "groups": json.loads(json.dumps(groups))},
        }

    def test_api_requires_the_exact_token_in_header_or_query(self):
        running = self._start()
        bad_tokens = [self.TOKEN[:-1], self.TOKEN + "x", self.TOKEN.upper(), "", "Bearer"]
        status, body = running.json("GET", "/api/summary")
        self.assertEqual(status, 401)
        self.assertIsInstance(body.get("error"), str)
        self.assertIn("token", body["error"].lower())
        self.assertIn("o_drive serve", body["error"])
        for bad in bad_tokens:
            status, body = running.json("GET", "/api/summary", {"Authorization": "Bearer " + bad})
            self.assertEqual(status, 401, bad)
            self.assertIn("error", body)
            status, body = running.json("GET", "/api/summary?token=" + urllib.parse.quote(bad))
            self.assertEqual(status, 401, bad)
            self.assertIn("error", body)
        for method, path in (("GET", "/api/scan"), ("POST", "/api/scan"), ("GET", "/api/folders?device=laptop-x&path=/")):
            status, body = running.json(method, path)
            self.assertEqual(status, 401, path)
            status, body = running.json(method, path, {"Authorization": "Bearer wrong-" + self.TOKEN})
            self.assertEqual(status, 401, path)
        # A token for another server must not work either.
        status, unused = running.json("GET", "/api/summary", {"Authorization": "Bearer " + secrets.token_urlsafe(32)})
        self.assertEqual(status, 401)

        status, by_header = running.json("GET", "/api/summary", self._auth())
        self.assertEqual(status, 200)
        status, by_query = running.json("GET", "/api/summary?token=" + urllib.parse.quote(self.TOKEN))
        self.assertEqual(status, 200)
        self.assertEqual(by_header, by_query)

    def test_generated_token_is_accepted(self):
        server = _server_module().make_server(
            self.index_path, home=str(self.home), scan_paths=[str(self.home)], device="laptop-x"
        )
        self.running = _Running(server)
        status, unused = self.running.json("GET", "/api/summary?token=" + urllib.parse.quote(server.token))
        self.assertEqual(status, 200)
        status, unused = self.running.json("GET", "/api/summary", {"Authorization": "Bearer " + server.token})
        self.assertEqual(status, 200)
        status, unused = self.running.json("GET", "/api/summary?token=" + urllib.parse.quote(self.TOKEN))
        self.assertEqual(status, 401)

    def test_unknown_api_paths_give_json_404(self):
        running = self._start()
        for path in ("/api/nothing-here", "/api/summary/extra", "/api/delete"):
            status, body = running.json("GET", path, self._auth())
            self.assertEqual(status, 404, path)
            self.assertIsInstance(body.get("error"), str)
            self.assertTrue(body["error"].strip())

    def test_summary_lists_every_device_with_scan_disks_folders_and_flags(self):
        running = self._start()
        status, body = running.json("GET", "/api/summary", self._auth())
        self.assertEqual(status, 200)
        conn = index.open_index(self.index_path)
        try:
            names = index.devices(conn)
            expected = {name: self._expected_device(conn, name) for name in names}
        finally:
            conn.close()
        self.assertEqual(sorted(names), ["laptop-x", "tablet-y"])
        self.assertIn("devices", body)
        self.assertEqual(len(body["devices"]), 2)
        got = {entry["device"]: entry for entry in body["devices"]}
        self.assertEqual(set(got), set(names))
        for name in names:
            entry = got[name]
            want = expected[name]
            for key in ("started_at", "duration_seconds", "files", "bytes", "bytes_text", "unreadable_dirs", "roots"):
                self.assertEqual(entry["scan"][key], want["scan"][key], (name, key))
            self.assertEqual(len(entry["disks"]), len(want["disks"]))
            for shown, disk in zip(entry["disks"], want["disks"]):
                self.assertEqual({k: shown[k] for k in disk}, disk)
            self.assertEqual([{k: f[k] for k in ("path", "bytes", "bytes_text")} for f in entry["folders"]], want["folders"])
            self.assertEqual(entry["flagged"]["total"], want["flagged"]["total"])
            self.assertEqual(entry["flagged"]["total_text"], want["flagged"]["total_text"])
            self.assertEqual(len(entry["flagged"]["groups"]), len(want["flagged"]["groups"]))
            for shown, group in zip(entry["flagged"]["groups"], want["flagged"]["groups"]):
                self.assertEqual({k: shown[k] for k in group if k != "biggest"}, {k: v for k, v in group.items() if k != "biggest"})
                self.assertEqual(
                    [{k: item[k] for k in ("path", "bytes", "bytes_text")} for item in shown["biggest"]],
                    group["biggest"],
                )

        laptop = got["laptop-x"]
        self.assertEqual(laptop["scan"]["started_at"], 1_700_000_100.5)
        self.assertEqual(laptop["scan"]["duration_seconds"], 2.75)
        self.assertEqual(laptop["scan"]["files"], self.laptop["files"])
        self.assertEqual(len(laptop["folders"]), 20)
        self.assertEqual(laptop["folders"][0]["path"], str(self.home / "project-22"))
        self.assertEqual(laptop["folders"][0]["bytes_text"], format_size(3_000 + 22 * 997_001))
        self.assertNotIn(str(self.home / "project-00"), [f["path"] for f in laptop["folders"]])
        reasons = {group["reason"] for group in laptop["flagged"]["groups"]}
        self.assertEqual(reasons, {"cache", "node_modules", "build"})
        self.assertEqual(laptop["flagged"]["total"], 1_234 + 2_500_000 + 777 + 1_000)
        self.assertEqual(laptop["flagged"]["total_text"], format_size(2_503_011))
        for group in laptop["flagged"]["groups"]:
            self.assertEqual(group["bytes_text"], format_size(group["bytes"]))
            for item in group["biggest"]:
                self.assertEqual(item["bytes_text"], format_size(item["bytes"]))

        tablet = got["tablet-y"]
        self.assertEqual(tablet["scan"]["roots"], [str(self.phone)])
        self.assertEqual(tablet["scan"]["bytes"], 4_400_999)
        self.assertEqual(tablet["scan"]["bytes_text"], format_size(4_400_999))
        self.assertEqual([f["path"] for f in tablet["folders"]], [str(self.phone / "DCIM"), str(self.phone / "Music")])
        self.assertEqual([f["bytes_text"] for f in tablet["folders"]], [format_size(4_400_000), format_size(999)])
        self.assertEqual(tablet["flagged"]["total"], 0)
        self.assertEqual(tablet["flagged"]["groups"], [])

    def test_summary_is_empty_without_an_index_or_without_scans(self):
        missing = self.base / "nowhere" / "o_drive" / "index.db"
        running = self._start(index_path=missing)
        status, body = running.json("GET", "/api/summary", self._auth())
        self.assertEqual(status, 200)
        self.assertEqual(body, {"devices": []})
        running.close()
        self.running = None

        empty = self.base / "empty" / "index.db"
        index.open_index(empty).close()
        running = self._start(index_path=empty)
        status, body = running.json("GET", "/api/summary?token=" + self.TOKEN)
        self.assertEqual(status, 200)
        self.assertEqual(body, {"devices": []})

    def test_folders_returns_children_of_a_path_from_the_index_only(self):
        running = self._start()
        conn = index.open_index(self.index_path)
        try:
            expected_odd = index.folders(conn, "laptop-x", parent=str(self.odd), limit=20)
            expected_tablet = index.folders(conn, "tablet-y", parent=str(self.phone), limit=20)
        finally:
            conn.close()
        self.assertEqual(len(expected_odd), 20)
        # The answer must come from the index, not from the disk.
        shutil.rmtree(self.odd)
        shutil.rmtree(self.phone)

        query = urllib.parse.urlencode({"device": "laptop-x", "path": str(self.odd)})
        status, body = running.json("GET", "/api/folders?" + query, self._auth())
        self.assertEqual(status, 200)
        self.assertEqual(body["device"], "laptop-x")
        self.assertEqual(body["path"], str(self.odd))
        self.assertEqual(
            [{k: f[k] for k in ("path", "bytes", "bytes_text")} for f in body["folders"]],
            [{"path": p, "bytes": b, "bytes_text": format_size(b)} for p, b in expected_odd],
        )
        self.assertEqual(body["folders"][0]["bytes"], max(b for _, b in expected_odd))
        self.assertEqual(len(body["folders"]), 20)

        query = urllib.parse.urlencode({"device": "tablet-y", "path": str(self.phone)})
        status, body = running.json("GET", "/api/folders?" + query + "&token=" + self.TOKEN)
        self.assertEqual(status, 200)
        self.assertEqual(
            [(f["path"], f["bytes"], f["bytes_text"]) for f in body["folders"]],
            [(p, b, format_size(b)) for p, b in expected_tablet],
        )
        self.assertEqual(body["folders"][0]["path"], str(self.phone / "DCIM"))

        query = urllib.parse.urlencode({"device": "laptop-x", "path": str(self.odd / "child-00")})
        status, body = running.json("GET", "/api/folders?" + query, self._auth())
        self.assertEqual(status, 200)
        self.assertEqual([(f["path"], f["bytes"]) for f in body["folders"]], [(str(self.odd / "child-00" / "grand"), 999)])

        query = urllib.parse.urlencode({"device": "laptop-x", "path": str(self.base / "never-scanned")})
        status, body = running.json("GET", "/api/folders?" + query, self._auth())
        self.assertEqual(status, 200)
        self.assertEqual(body["folders"], [])

    def test_folders_parameter_errors(self):
        running = self._start()
        status, body = running.json("GET", "/api/folders?" + urllib.parse.urlencode({"path": str(self.home)}), self._auth())
        self.assertEqual(status, 400)
        self.assertIn("device", body["error"])
        status, body = running.json("GET", "/api/folders?device=laptop-x", self._auth())
        self.assertEqual(status, 400)
        self.assertIn("path", body["error"])
        status, body = running.json("GET", "/api/folders", self._auth())
        self.assertEqual(status, 400)
        self.assertIsInstance(body["error"], str)

        query = urllib.parse.urlencode({"device": "unscanned-phone", "path": str(self.home)})
        status, body = running.json("GET", "/api/folders?" + query, self._auth())
        self.assertEqual(status, 404)
        self.assertIn("scan", body["error"].lower())


if __name__ == "__main__":
    unittest.main()
