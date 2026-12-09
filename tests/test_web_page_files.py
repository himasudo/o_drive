"""Acceptance tests for the page in o_drive/web/: its files, how they are served, and what they contain."""

import html.parser
import http.client
import io
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import o_drive

WEB = Path(o_drive.__file__).resolve().parent / "web"
PAGE_FILES = ("index.html", "app.js", "style.css")


def _read(name):
    path = WEB / name
    if not path.is_file():
        raise AssertionError("o_drive/web/%s is missing" % name)
    return path.read_text(encoding="utf-8")


def _strip_js_comments(src):
    """Drop // and /* */ comments outside string literals, so checks look at code only."""
    out = []
    i, n = 0, len(src)
    quote = None
    while i < n:
        c = src[i]
        if quote:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(src[i + 1])
                i += 2
                continue
            if c == quote:
                quote = None
            i += 1
            continue
        if c in "\"'`":
            quote = c
            out.append(c)
            i += 1
            continue
        if src.startswith("//", i):
            j = src.find("\n", i)
            i = n if j < 0 else j
            continue
        if src.startswith("/*", i):
            j = src.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


# -- in-memory requests to a server from make_server, as in the serve-api tests

class _FakeSocket:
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
        return ("127.0.0.1", 50001)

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


def _get(server, path):
    lines = ["GET %s HTTP/1.1" % path, "Host: 127.0.0.1", "Connection: close", "Content-Length: 0"]
    connection = _FakeSocket(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
    server.finish_request(connection, ("127.0.0.1", 50001))
    response = http.client.HTTPResponse(_Reply(connection.sent), method="GET")
    response.begin()
    return response.status, response.getheader("Content-Type", ""), response.read()


def _media(ctype):
    return ctype.split(";")[0].strip().lower()


class ServedPageTests(unittest.TestCase):
    def setUp(self):
        from o_drive import server
        self.temporary = tempfile.TemporaryDirectory()
        base = Path(self.temporary.name)
        self.server = server.make_server(
            base / "idx" / "index.db", home=str(base), scan_paths=[str(base)],
            device="page-box", token="pg-" + "k7" * 20,
        )

    def tearDown(self):
        self.server.server_close()
        self.temporary.cleanup()

    def test_the_three_page_files_exist(self):
        for name in PAGE_FILES:
            self.assertTrue((WEB / name).is_file(), name)

    def test_root_serves_index_html_linking_the_script_and_the_stylesheet(self):
        for path in ("/", "/?token=pg-" + "k7" * 20, "/?token=wrong%20one&x=1", "/index.html"):
            status, ctype, body = _get(self.server, path)
            self.assertEqual(status, 200, path)
            self.assertEqual(_media(ctype), "text/html", path)
            text = body.decode("utf-8")
            self.assertIn('<script src="app.js"', text, path)
            self.assertIn('<link rel="stylesheet" href="style.css"', text, path)
            self.assertEqual(body, (WEB / "index.html").read_bytes(), path)

    def test_script_and_stylesheet_are_served_with_their_types(self):
        for name, media in (("app.js", "text/javascript"), ("style.css", "text/css")):
            status, ctype, body = _get(self.server, "/" + name)
            self.assertEqual(status, 200, name)
            self.assertEqual(_media(ctype), media, name)
            self.assertEqual(body, (WEB / name).read_bytes(), name)
            self.assertTrue(body.strip(), name)


class NothingFromTheInternetTests(unittest.TestCase):
    REMOTE = [
        re.compile(r"https?://", re.I),
        re.compile(r"\b(?:src|href)\s*=\s*[\"']?//[^\s/]", re.I),
        re.compile(r"url\(\s*[\"']?//", re.I),
        re.compile(r"@import\s+(?:url\(\s*)?[\"']?(?:[a-z]+:)?//", re.I),
    ]

    def test_page_files_exist_before_checking_them(self):
        for name in PAGE_FILES:
            self.assertTrue((WEB / name).is_file(), name)

    def test_no_file_in_the_web_folder_refers_to_a_remote_address(self):
        files = [p for p in WEB.rglob("*") if p.is_file()] if WEB.is_dir() else []
        self.assertTrue(files)
        for path in files:
            text = path.read_bytes().decode("utf-8", "replace")
            for pattern in self.REMOTE:
                self.assertIsNone(pattern.search(text), "%s matches %s" % (path.name, pattern.pattern))


class _ButtonFinder(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = {}
        self.stack = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        ident = attrs.get("id")
        if ident:
            self.ids.setdefault(ident, {"tag": tag, "text": ""})
        self.stack.append((tag, ident))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        for unused, ident in self.stack:
            if ident:
                self.ids[ident]["text"] += data


class PageMarkupTests(unittest.TestCase):
    def setUp(self):
        self.html = _read("index.html")
        finder = _ButtonFinder()
        finder.feed(self.html)
        self.ids = finder.ids

    def test_scan_again_button(self):
        self.assertIn("scan-again", self.ids)
        button = self.ids["scan-again"]
        self.assertEqual(button["tag"], "button")
        self.assertEqual(" ".join(button["text"].split()), "Scan again")

    def test_the_page_loads_app_js_and_style_css_only_from_the_same_folder(self):
        scripts = re.findall(r"<script\b[^>]*\bsrc\s*=\s*[\"']([^\"']*)[\"']", self.html, re.I)
        self.assertEqual(scripts, ["app.js"])
        sheets = re.findall(r"<link\b[^>]*\bhref\s*=\s*[\"']([^\"']*)[\"']", self.html, re.I)
        self.assertIn("style.css", sheets)


class ScriptTests(unittest.TestCase):
    def setUp(self):
        self.raw = _read("app.js")
        self.js = _strip_js_comments(self.raw)
        self.html = _read("index.html")
        self.css = _read("style.css")
        self.page_text = self.js + "\n" + self.html

    def test_script_parses(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("node is not installed")
        module = re.search(r"<script\b[^>]*type\s*=\s*[\"']module[\"']", self.html, re.I)
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / ("app.mjs" if module else "app.js")
            copy.write_text(self.raw, encoding="utf-8")
            done = subprocess.run([node, "--check", str(copy)], capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_token_comes_from_the_address_and_goes_in_a_bearer_header(self):
        self.assertRegex(self.js, r"location|document\.URL")
        self.assertRegex(self.js, r"[\"'`]token[\"'`]|token=")
        self.assertIn("Authorization", self.js)
        self.assertIn("Bearer ", self.js)

    def test_calls_every_api_endpoint(self):
        for endpoint in ("/api/summary", "/api/folders", "/api/scan"):
            self.assertIn(endpoint, self.js, endpoint)
        self.assertRegex(self.js, r"(?i)[\"'`]POST[\"'`]")
        self.assertIn("fetch", self.js)

    def test_folder_requests_are_url_encoded(self):
        self.assertRegex(self.js, r"encodeURIComponent|URLSearchParams")
        self.assertRegex(self.js, r"\bpath\b")

    def test_missing_or_wrong_token_tells_the_user_to_use_o_drive_serve(self):
        self.assertRegex(self.js, r"\b401\b")
        self.assertIn("o_drive serve", self.page_text)

    def test_summary_fields_are_shown(self):
        for key in ("started_at", "unreadable_dirs", "why", "label", "biggest", "bytes_text",
                    "total_text", "groups", "disks", "folders", "flagged"):
            self.assertIn(key, self.js, key)
        for part in ("size", "used", "free"):
            self.assertTrue(part + "_text" in self.js or (part in self.js and "_text" in self.js), part)

    def test_scan_time_is_shown_as_local_date_and_time(self):
        self.assertRegex(self.js, r"\bDate\b")
        self.assertRegex(self.js, r"toLocale(?:String|DateString|TimeString)|DateTimeFormat|getHours")

    def test_disks_get_a_usage_bar_with_a_width(self):
        self.assertIn("usage-bar", self.js + self.html)
        self.assertIn("usage-bar", self.css)
        self.assertRegex(self.js, r"width")
        self.assertIn("%", self.js)

    def test_empty_index_message_mentions_o_drive_scan(self):
        self.assertIn("o_drive scan", self.page_text)
        self.assertIn("Scan again", self.page_text)

    def test_api_text_goes_in_with_text_content(self):
        self.assertRegex(self.js, r"textContent|createTextNode|innerText")

    def test_html_is_only_ever_set_from_fixed_strings(self):
        sinks = re.compile(r"\.(?:innerHTML|outerHTML)\s*\+?=\s*|insertAdjacentHTML\s*\(|document\.write(?:ln)?\s*\(")
        literal = re.compile(r"\s*(?:\"[^\"\\\n]*\"|'[^'\\\n]*'|`[^`$\\]*`)\s*(?:[;,)\n}]|$)")
        for match in sinks.finditer(self.js):
            rest = self.js[match.end():]
            if match.group(0).startswith("insertAdjacentHTML"):
                comma = rest.find(",")
                self.assertGreaterEqual(comma, 0)
                rest = rest[comma + 1:]
            self.assertIsNotNone(literal.match(rest), "HTML built from data: %r" % self.js[match.start():match.end() + 60])

    def test_scan_progress_polling(self):
        self.assertIn("scan-progress", self.js + self.html)
        self.assertIn("scan-again", self.js)
        self.assertRegex(self.js, r"\.disabled\b")
        self.assertRegex(self.js, r"setTimeout|setInterval")
        self.assertRegex(self.js, r"\b1000\b|\b1e3\b|\b1_000\b")
        for word in ("running", "done", "failed", "error", "current", "files"):
            self.assertRegex(self.js, r"\b%s\b" % word, word)
        self.assertRegex(self.js, r"\b409\b")


if __name__ == "__main__":
    unittest.main()
