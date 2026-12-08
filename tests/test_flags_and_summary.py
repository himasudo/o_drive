import contextlib
import datetime
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from o_drive import cli, flags, index
from o_drive.scan import scan
from o_drive.sizes import format_size


class FlaggedItemsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.home = self.base / "home"
        self.home.mkdir()
        self.connection = index.open_index(self.base / "data" / "index.db")

    def tearDown(self):
        self.connection.close()
        self.temporary.cleanup()

    def _file(self, relative, size, mtime=None):
        path = self.home / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def _snapshot(self):
        return {
            str(path.relative_to(self.home)): (path.read_bytes(), path.stat().st_mtime_ns)
            for path in self.home.rglob("*") if path.is_file()
        }

    def test_flagged_folders_downloads_are_outermost_and_do_not_change_files(self):
        started = 2_000_000_000
        old = started - 30 * 86400 - 1
        boundary = started - 30 * 86400
        self._file(".cache/cache.bin", 11)
        self._file(".cache/inner/__pycache__/compiled.pyc", 13)
        self._file("standalone/__pycache__/bytecode", 37)
        self._file(".local/share/Trash/old-file", 17)
        self._file("work-env/pyvenv.cfg", 3)
        self._file("work-env/lib/node_modules/package.js", 29)
        self._file("deps/node_modules/module.js", 31)
        self._file("python-app/pyproject.toml", 5)
        self._file("python-app/build/output", 41)
        self._file("python-app/dist/output", 43)
        self._file("rust-app/Cargo.toml", 5)
        self._file("rust-app/target/output", 47)
        self._file("lonely/build/output", 61)
        old_iso = self._file("Downloads/obsolete.ISO", 53, old)
        old_archive = self._file("Downloads/nested/release.TAR.GZ", 59, old)
        self._file("Downloads/fresh.zip", 67, started - 10)
        self._file("Downloads/exactly-thirty-days.zip", 71, boundary)
        self._file("Downloads/notes.txt", 73, old)
        before = self._snapshot()

        scan(self.connection, [self.home], device="flag-device", clock=iter((started, started + 4.25)).__next__)
        items = flags.flagged(self.connection, "flag-device", home=self.home)

        expected = {
            str(self.home / ".cache"): ("cache", 24),
            str(self.home / "standalone/__pycache__"): ("cache", 37),
            str(self.home / ".local/share/Trash"): ("trash", 17),
            str(self.home / "work-env"): ("venv", 32),
            str(self.home / "deps/node_modules"): ("node_modules", 31),
            str(self.home / "python-app/build"): ("build", 41),
            str(self.home / "python-app/dist"): ("build", 43),
            str(self.home / "rust-app/target"): ("build", 47),
            str(old_iso): ("download", 53),
            str(old_archive): ("download", 59),
        }
        self.assertEqual(
            {item["path"]: (item["reason"], item["bytes"]) for item in items}, expected
        )
        self.assertTrue(all(os.path.isabs(item["path"]) for item in items))
        self.assertEqual(sum(item["bytes"] for item in items), sum(size for _, size in expected.values()))
        self.assertEqual(self._snapshot(), before)
        self.assertEqual(flags.flagged(self.connection, "unscanned-device", home=self.home), [])

    def test_only_the_latest_scan_for_a_device_is_used(self):
        old_scan = self.connection.execute(
            "INSERT INTO scans VALUES (NULL, ?, ?, ?, ?, ?, ?, ?)",
            ("twice", "[]", 1000, 0, 1, 90, 0),
        ).lastrowid
        new_scan = self.connection.execute(
            "INSERT INTO scans VALUES (NULL, ?, ?, ?, ?, ?, ?, ?)",
            ("twice", "[]", 2000, 0, 1, 40, 0),
        ).lastrowid
        self.connection.execute(
            "INSERT INTO files VALUES (?, ?, ?, ?)", (old_scan, str(self.home / ".cache" / "old"), 90, 0)
        )
        newest = self.home / "new/node_modules/package"
        self.connection.execute("INSERT INTO files VALUES (?, ?, ?, ?)", (new_scan, str(newest), 40, 0))
        self.connection.commit()

        self.assertEqual(
            flags.flagged(self.connection, "twice", home=self.home),
            [{"path": str(self.home / "new/node_modules"), "reason": "node_modules", "bytes": 40}],
        )

    def test_by_reason_groups_totals_counts_and_only_the_five_biggest(self):
        items = [
            {"path": "/cache/%d" % size, "reason": "cache", "bytes": size}
            for size in (1, 80, 20, 60, 40, 100)
        ] + [
            {"path": "/env", "reason": "venv", "bytes": 270},
            {"path": "/modules", "reason": "node_modules", "bytes": 7},
        ]

        groups = flags.by_reason(items)

        self.assertEqual([group["reason"] for group in groups], ["cache", "venv", "node_modules"])
        cache = groups[0]
        self.assertEqual((cache["bytes"], cache["count"]), (301, 6))
        self.assertEqual([item["bytes"] for item in cache["biggest"]], [100, 80, 60, 40, 20])
        self.assertEqual(cache["biggest"][0], {"path": "/cache/100", "bytes": 100})
        for group in groups:
            self.assertIsInstance(group["label"], str)
            self.assertTrue(group["label"].strip())
            self.assertNotEqual(group["label"], group["reason"])


class SummaryTests(unittest.TestCase):
    def test_summary_reports_the_latest_scan_disks_folders_flags_and_total(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            home = base / "home"
            home.mkdir()
            for number in range(24):
                folder = home / ("rank-%02d" % number)
                folder.mkdir()
                (folder / "payload").write_bytes(b"x" * (1000 + number))
            cache_file = home / ".cache" / "payload"
            cache_file.parent.mkdir()
            cache_file.write_bytes(b"c" * 1500)
            old_download = home / "Downloads" / "installer.zip"
            old_download.parent.mkdir()
            old_download.write_bytes(b"d" * 2500)
            started = 1_700_000_000
            os.utime(old_download, (started - 30 * 86400 - 1, started - 30 * 86400 - 1))
            data = base / "data"
            device = "summary-host"
            path = data / "o_drive" / "index.db"
            connection = index.open_index(path)
            try:
                record = scan(connection, [home], device=device, clock=iter((started, started + 2.5)).__next__)
                shown = index.folders(connection, device, limit=20)
                hidden = index.folders(connection, device, limit=100)[20:]
                disks = index.disks(connection, device)
            finally:
                connection.close()

            output = io.StringIO()
            with patch.dict(os.environ, {"HOME": str(home), "XDG_DATA_HOME": str(data)}, clear=False), patch(
                "o_drive.cli.socket.gethostname", return_value=device
            ), contextlib.redirect_stdout(output):
                self.assertEqual(cli.main(["summary"]), 0)
            text = output.getvalue()

            self.assertIn(datetime.datetime.fromtimestamp(started).strftime("%Y-%m-%d %H:%M"), text)
            self.assertIn("2.5", text)
            self.assertIn("Files: %d" % record["files"], text)
            self.assertIn("Unreadable folders: %d" % record["unreadable_dirs"], text)
            for disk in disks:
                self.assertIn(disk["mount"], text)
                for field in ("size", "used", "free"):
                    self.assertIn(format_size(disk[field]), text)
            for folder, size in shown:
                self.assertIn(folder, text)
                self.assertIn(format_size(size), text)
            for folder, unused_size in hidden:
                self.assertNotIn(folder, text)
            self.assertIn(str(cache_file.parent), text)
            self.assertIn(str(old_download), text)
            for group in flags.by_reason([
                {"path": str(cache_file.parent), "reason": "cache", "bytes": 1500},
                {"path": str(old_download), "reason": "download", "bytes": 2500},
            ]):
                self.assertIn(group["label"], text)
            self.assertIn(format_size(4000), text)

    def test_summary_without_an_index_or_completed_scan_says_how_to_start(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            home = base / "home"
            home.mkdir()
            data = base / "data"
            path = data / "o_drive" / "index.db"
            with patch.dict(os.environ, {"HOME": str(home), "XDG_DATA_HOME": str(data)}, clear=False):
                first = io.StringIO()
                with contextlib.redirect_stdout(first):
                    self.assertEqual(cli.main(["summary"]), 1)
                self.assertFalse(path.exists())
                connection = index.open_index(path)
                connection.close()
                second = io.StringIO()
                with contextlib.redirect_stdout(second):
                    self.assertEqual(cli.main(["summary"]), 1)
            for text in (first.getvalue(), second.getvalue()):
                self.assertIn("no scan", text.lower())
                self.assertIn("o_drive scan", text)


if __name__ == "__main__":
    unittest.main()
