import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from o_drive import cli
from o_drive.disks import filesystems
from o_drive.index import latest_scan, open_index


class DiskAndCliTests(unittest.TestCase):
    def test_filesystems_deduplicates_a_device_and_reports_statvfs_bytes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = root / "first"
            second = root / "second"
            first.mkdir()
            second.mkdir()
            result = filesystems([first, second])
            self.assertEqual(len(result), 1)
            info = os.statvfs(first)
            current = first.resolve()
            device = current.stat().st_dev
            while current.parent != current and current.parent.stat().st_dev == device:
                current = current.parent
            self.assertEqual(result[0], {
                "mount": str(current),
                "size": info.f_blocks * info.f_frsize,
                "used": (info.f_blocks - info.f_bfree) * info.f_frsize,
                "free": info.f_bavail * info.f_frsize,
            })
            self.assertEqual(filesystems([]), [])

    def test_scan_command_prints_summary_and_uses_xdg_index(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = base / "source"
            root.mkdir()
            (root / "payload.bin").write_bytes(b"a" * 1500)
            data = base / "xdg-data"
            output = io.StringIO()
            with patch.dict(os.environ, {"XDG_DATA_HOME": str(data)}, clear=False), contextlib.redirect_stdout(output):
                self.assertEqual(cli.main(["scan", str(root)]), 0)
            text = output.getvalue().lower()
            self.assertIn("1", text)
            self.assertIn("1.5 kb", text)
            self.assertIn("unreadable", text)
            index_path = data / "o_drive" / "index.db"
            self.assertTrue(index_path.is_file())
            connection = open_index(index_path)
            self.assertEqual(latest_scan(connection, __import__("socket").gethostname())["files"], 1)
            connection.close()

    def test_scan_command_defaults_to_home_and_missing_path_does_not_create_an_index(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            home = base / "home"
            home.mkdir()
            (home / "home-file").write_bytes(b"q" * 7)
            data = base / "data"
            with patch.dict(os.environ, {"HOME": str(home), "XDG_DATA_HOME": str(data)}, clear=False), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(["scan"]), 0)
            connection = open_index(data / "o_drive" / "index.db")
            self.assertEqual(latest_scan(connection, __import__("socket").gethostname())["roots"], [str(home)])
            connection.close()

            absent_data = base / "absent-data"
            missing = base / "missing-folder"
            error = io.StringIO()
            with patch.dict(os.environ, {"XDG_DATA_HOME": str(absent_data)}, clear=False), contextlib.redirect_stdout(error):
                self.assertEqual(cli.main(["scan", str(missing)]), 1)
            self.assertIn(str(missing), error.getvalue())
            self.assertIn("check", error.getvalue().lower())
            self.assertFalse((absent_data / "o_drive" / "index.db").exists())


if __name__ == "__main__":
    unittest.main()
