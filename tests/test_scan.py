import os
import time
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from o_drive.index import devices, disks, files, folders, latest_scan, open_index
from o_drive.scan import scan


class ScanTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.root = self.base / "tree"
        self.root.mkdir()
        (self.root / "alpha").mkdir()
        (self.root / "alpha" / "deep").mkdir()
        (self.root / "beta").mkdir()
        (self.root / "top.bin").write_bytes(b"t" * 10)
        (self.root / "alpha" / "one.bin").write_bytes(b"a" * 120)
        (self.root / "alpha" / "deep" / "two.bin").write_bytes(b"b" * 400)
        (self.root / "beta" / "three.bin").write_bytes(b"c" * 200)
        self.stamp = 1_650_000_000.75
        os.utime(self.root / "alpha" / "one.bin", (self.stamp, self.stamp))
        self.outside = self.base / "outside"
        self.outside.mkdir()
        (self.outside / "secret.bin").write_bytes(b"x" * 5000)
        (self.root / "linked-outside").symlink_to(self.outside, target_is_directory=True)
        (self.root / "linked-file").symlink_to(self.root / "top.bin")
        self.connection = open_index(self.base / "data" / "index.db")

    def tearDown(self):
        self.connection.close()
        self.temporary.cleanup()

    def test_scan_indexes_regular_files_without_following_links_and_reports_folders(self):
        values = iter((40.25, 43.75))
        progress_calls = []
        record = scan(
            self.connection,
            [self.root],
            device="workstation",
            clock=lambda: next(values),
            progress=lambda *value: progress_calls.append(value),
        )

        absolute_root = str(self.root.resolve())
        self.assertEqual(record["device"], "workstation")
        self.assertEqual(record["roots"], [absolute_root])
        self.assertEqual(record["started_at"], 40.25)
        self.assertEqual(record["duration_seconds"], 3.5)
        self.assertEqual(record["files"], 4)
        self.assertEqual(record["bytes"], 730)
        self.assertEqual(record["unreadable_dirs"], 0)
        self.assertEqual(latest_scan(self.connection, "workstation"), record)
        self.assertEqual(devices(self.connection), ["workstation"])

        indexed = list(files(self.connection, "workstation"))
        self.assertEqual({path for path, _, _ in indexed}, {
            str(self.root / "top.bin"),
            str(self.root / "alpha" / "one.bin"),
            str(self.root / "alpha" / "deep" / "two.bin"),
            str(self.root / "beta" / "three.bin"),
        })
        modified = next(mtime for path, _, mtime in indexed if path.endswith("one.bin"))
        self.assertIn(modified, (self.stamp, float(int(self.stamp))))
        self.assertEqual(
            folders(self.connection, "workstation"),
            [(str(self.root / "alpha"), 520), (str(self.root / "beta"), 200)],
        )
        self.assertEqual(folders(self.connection, "workstation", str(self.root / "alpha")), [(str(self.root / "alpha" / "deep"), 400)])
        self.assertEqual(folders(self.connection, "workstation", str(self.root / "not-indexed")), [])
        self.assertTrue(progress_calls)
        self.assertEqual(progress_calls[-1][:2], (4, 730))
        self.assertTrue(os.path.isabs(progress_calls[-1][2]))
        self.assertEqual(len(disks(self.connection, "workstation")), 1)

    def test_unreadable_directory_is_skipped_without_stopping_the_scan(self):
        blocked = self.root / "blocked"
        blocked.mkdir()
        (blocked / "not-seen.bin").write_bytes(b"z" * 99)
        real_scandir = os.scandir

        def restricted_scandir(path):
            if os.fspath(path) == str(blocked):
                raise PermissionError("denied for test")
            return real_scandir(path)

        with patch("o_drive.scan.os.scandir", side_effect=restricted_scandir):
            record = scan(self.connection, [self.root], device="restricted")
        self.assertEqual(record["unreadable_dirs"], 1)
        self.assertEqual(record["files"], 4)

    def test_failed_or_invalid_replacement_leaves_completed_device_and_other_devices_intact(self):
        first = scan(self.connection, [self.root], device="laptop")
        other_root = self.base / "other"
        other_root.mkdir()
        (other_root / "phone.bin").write_bytes(b"p" * 23)
        other = scan(self.connection, [other_root], device="phone")
        old_files = list(files(self.connection, "laptop"))
        old_folders = folders(self.connection, "laptop")
        old_disks = disks(self.connection, "laptop")
        (self.root / "new.bin").write_bytes(b"n" * 81)

        def stop_progress(*unused):
            raise RuntimeError("interrupt scan")

        with self.assertRaisesRegex(RuntimeError, "interrupt scan"):
            scan(self.connection, [self.root], device="laptop", progress=stop_progress)
        self.assertEqual(latest_scan(self.connection, "laptop"), first)
        self.assertEqual(list(files(self.connection, "laptop")), old_files)
        self.assertEqual(folders(self.connection, "laptop"), old_folders)
        self.assertEqual(disks(self.connection, "laptop"), old_disks)
        self.assertEqual(latest_scan(self.connection, "phone"), other)
        self.assertEqual(devices(self.connection), ["laptop", "phone"])

        missing = self.base / "does-not-exist"
        progress_calls = []
        with self.assertRaises(FileNotFoundError) as failure:
            scan(self.connection, [self.root, missing], device="laptop", progress=lambda *item: progress_calls.append(item))
        self.assertIn(str(missing), str(failure.exception))
        self.assertEqual(progress_calls, [])
        self.assertEqual(latest_scan(self.connection, "laptop"), first)

    def test_scanning_does_not_change_the_scanned_tree_or_neighbouring_files(self):
        neighbour = self.base / "neighbour.txt"
        neighbour.write_text("do not touch", encoding="utf-8")

        def snapshot(path):
            result = {}
            for current, directories, names in os.walk(path):
                current_path = Path(current)
                result[str(current_path.relative_to(self.base))] = ("directory", current_path.stat().st_mtime_ns)
                for name in directories + names:
                    item = current_path / name
                    info = item.lstat()
                    if item.is_symlink():
                        result[str(item.relative_to(self.base))] = ("link", os.readlink(item))
                    elif item.is_file():
                        result[str(item.relative_to(self.base))] = ("file", info.st_size, info.st_mtime_ns, item.read_bytes())
            info = neighbour.stat()
            result["neighbour.txt"] = ("file", info.st_size, info.st_mtime_ns, neighbour.read_bytes())
            return result

        before = snapshot(self.root)
        scan(self.connection, [self.root], device="read-only")
        self.assertEqual(snapshot(self.root), before)

    def test_twenty_thousand_files_complete_within_the_scaling_budget(self):
        large_root = self.base / "large"
        large_root.mkdir()
        for directory_number in range(20):
            directory = large_root / ("part-%02d" % directory_number)
            directory.mkdir()
            for file_number in range(1000):
                (directory / ("file-%04d" % file_number)).write_bytes(b"x")
        began = time.monotonic()
        record = scan(self.connection, [large_root], device="large-tree")
        elapsed = time.monotonic() - began
        self.assertEqual(record["files"], 20_000)
        self.assertLess(elapsed, 10.0)


if __name__ == "__main__":
    unittest.main()
