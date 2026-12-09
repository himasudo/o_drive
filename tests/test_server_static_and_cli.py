import contextlib
import http.client
import io
import json
import os
import shutil
import socket
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import o_drive
from o_drive import cli, index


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


WEB = Path(o_drive.__file__).resolve().parent / "web"
PACKAGE = WEB.parent


def _media(ctype):
    return ctype.split(";")[0].strip().lower()


class StaticFileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.created_web = not WEB.exists()
        WEB.mkdir(exist_ok=True)
        tag = "zz-accept-" + uuid.uuid4().hex[:10]
        cls.tag = tag
        cls.probes = {
            tag + ".js": (b"console.log('probe ' + 41);\n", "text/javascript"),
            tag + ".CSS".lower(): (b"body { margin: 3px; }\n", "text/css"),
            tag + "-page.html": ("<p>café probe</p>\n".encode("utf-8"), "text/html"),
        }
        for name, (content, unused) in cls.probes.items():
            (WEB / name).write_bytes(content)
        cls.dotted = tag + "..dots.css"
        (WEB / cls.dotted).write_bytes(b"p { color: red; }")
        cls.subdir = WEB / (tag + "-dir")
        cls.subdir.mkdir()
        (cls.subdir / "inner.css").write_bytes(b"inner {}")

    @classmethod
    def tearDownClass(cls):
        for name in list(cls.probes) + [cls.dotted]:
            (WEB / name).unlink()
        shutil.rmtree(cls.subdir)
        if cls.created_web and not any(WEB.iterdir()):
            WEB.rmdir()

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        server = _server_module().make_server(
            self.base / "data" / "index.db", home=str(self.base), scan_paths=[str(self.base)],
            device="static-host", token="static-" + "W" * 40,
        )
        self.running = _Running(server)

    def tearDown(self):
        self.running.close()
        self.temporary.cleanup()

    def test_files_in_the_web_folder_are_served_without_a_token(self):
        for name, (content, media) in self.probes.items():
            status, ctype, body = self.running.request("GET", "/" + name)
            self.assertEqual(status, 200, name)
            self.assertEqual(_media(ctype), media, name)
            self.assertEqual(body, content, name)

    def test_root_serves_index_html_or_404_when_it_is_missing(self):
        page = WEB / "index.html"
        for path in ("/", "/?token=whatever"):
            status, ctype, body = self.running.request("GET", path)
            if page.is_file():
                self.assertEqual(status, 200, path)
                self.assertEqual(_media(ctype), "text/html")
                self.assertEqual(body, page.read_bytes())
            else:
                self.assertEqual(status, 404, path)
        status, unused, unused_body = self.running.request("GET", "/" + self.tag + ".js")
        self.assertEqual(status, 200)

    def test_paths_outside_or_below_the_web_folder_give_404(self):
        secret = (PACKAGE / "__init__.py").read_bytes()
        paths = [
            "/" + self.tag + "-missing.js",
            "/" + self.tag + "-dir/inner.css",
            "/" + self.tag + "-dir",
            "/" + self.tag + "-dir/",
            "/" + self.dotted,
            "/../__init__.py",
            "/..%2F__init__.py",
            "/%2e%2e/__init__.py",
            "/web/" + self.tag + ".js",
            "/./" + self.tag + ".js",
            "/..",
            "/" + self.tag + ".js/..",
        ]
        for path in paths:
            status, unused, body = self.running.request("GET", path)
            self.assertEqual(status, 404, path)
            self.assertNotIn(b"__version__", body, path)
            self.assertNotIn(b"inner {}", body, path)
        status, unused, unused_body = self.running.request("GET", "/" + self.tag + ".js")
        self.assertEqual(status, 200)
        self.assertEqual((PACKAGE / "__init__.py").read_bytes(), secret)


class _FakeServer:
    def __init__(self, port, token, log, output):
        self.server_address = ("127.0.0.1", port)
        self.token = token
        self.log = log
        self.output = output

    def serve_forever(self, *unused_args, **unused_kwargs):
        self.log.append(("serve_forever", self.output.getvalue()))
        raise KeyboardInterrupt

    def shutdown(self):
        self.log.append(("shutdown", None))

    def server_close(self):
        self.log.append(("server_close", None))


class ServeCommandTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.home = self.base / "person"
        self.home.mkdir()
        self.data = self.base / "xdg"
        self.environment = patch.dict(os.environ, {"HOME": str(self.home), "XDG_DATA_HOME": str(self.data)}, clear=False)
        self.environment.start()
        self.addCleanup(self.environment.stop)
        _server_module()

    def tearDown(self):
        self.temporary.cleanup()

    def _run(self, argv, bound_port, token, error=None):
        calls = []
        log = []
        output = io.StringIO()

        def fake_make_server(*args, **kwargs):
            calls.append((args, kwargs))
            if error is not None:
                raise error
            return _FakeServer(bound_port, token, log, output)

        errors = io.StringIO()
        with patch("o_drive.server.make_server", side_effect=fake_make_server), contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            code = cli.main(argv)
        return code, calls, log, output.getvalue(), errors.getvalue()

    def _check_call(self, calls, port):
        self.assertEqual(len(calls), 1)
        args, kwargs = calls[0]
        kwargs = dict(kwargs)
        if args:
            self.assertEqual(len(args), 1)
            index_path = args[0]
        else:
            index_path = kwargs.pop("index_path")
        self.assertEqual(os.fspath(index_path), os.fspath(index.default_index_path()))
        self.assertEqual(os.fspath(index_path), str(self.data / "o_drive" / "index.db"))
        self.assertEqual(kwargs.get("port"), port)
        self.assertEqual(kwargs.get("home"), str(self.home))
        self.assertEqual(list(kwargs.get("scan_paths")), [str(self.home)])
        self.assertEqual(kwargs.get("device"), socket.gethostname())

    def test_serve_uses_the_default_port_prints_the_address_and_closes_on_interrupt(self):
        token = "tok-" + "Pq8" * 12
        code, calls, log, out, unused = self._run(["serve"], 40417, token)
        self.assertEqual(code, 0)
        self._check_call(calls, 8765)
        address = "http://127.0.0.1:40417/?token=" + token
        self.assertIn(address, out)
        self.assertEqual(log[0][0], "serve_forever")
        self.assertIn(address, log[0][1])
        self.assertIn(("server_close", None), log[1:])

    def test_serve_passes_the_chosen_port(self):
        token = "another-" + "z" * 33
        code, calls, log, out, unused = self._run(["serve", "--port", "9311"], 9311, token)
        self.assertEqual(code, 0)
        self._check_call(calls, 9311)
        self.assertIn("http://127.0.0.1:9311/?token=" + token, out)
        self.assertIn(("server_close", None), log)

    def test_serve_reports_a_port_that_cannot_be_used(self):
        code, calls, log, out, err = self._run(
            ["serve", "--port", "6123"], 6123, "unused", error=OSError(98, "Address already in use")
        )
        self.assertEqual(code, 1)
        self._check_call(calls, 6123)
        text = out + err
        self.assertIn("6123", text)
        self.assertIn("--port", text)
        self.assertNotIn("http://127.0.0.1:6123/?token=", text)
        self.assertEqual(log, [])

    def test_help_lists_serve(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as stop:
            cli.main(["--help"])
        self.assertEqual(stop.exception.code, 0)
        self.assertIn("serve", out.getvalue())


if __name__ == "__main__":
    unittest.main()
