import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from o_drive.index import open_index
from o_drive.scan import scan


def blocks_stat(blocks):
    def fake(path):
        real = os.lstat(path)
        return SimpleNamespace(
            st_size=real.st_size, st_blocks=blocks, st_mtime=real.st_mtime,
            st_dev=real.st_dev, st_ino=real.st_ino, st_nlink=real.st_nlink,
        )
    return fake


class NestedRootsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.connection = open_index(self.base / "idx" / "index.db")

    def tearDown(self):
        self.connection.close()
        self.temporary.cleanup()

    def make(self, relative, size=1):
        path = self.base / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"n" * size)
        return path

    def rows(self, device):
        sid, files_count, total, roots = self.connection.execute(
            "SELECT id, files, bytes, roots FROM scans WHERE device = ? ORDER BY id DESC LIMIT 1", (device,)
        ).fetchone()
        files = sorted(self.connection.execute("SELECT path, size FROM files WHERE scan_id = ?", (sid,)))
        space = sorted(self.connection.execute("SELECT path, disk_bytes FROM file_space WHERE scan_id = ?", (sid,)))
        return files_count, total, json.loads(roots), files, space

    def test_inner_root_after_outer_is_recorded_once(self):
        top = self.make("T/top.bin", 7)
        inner = self.make("T/sub/f.bin", 13)
        record = scan(self.connection, [self.base / "T", self.base / "T" / "sub"], device="nest", stat=blocks_stat(3))
        count, total, roots, files, space = self.rows("nest")
        self.assertEqual(files, [(str(inner), 13), (str(top), 7)])
        self.assertEqual(space, [(str(inner), 1536), (str(top), 1536)])
        self.assertEqual(count, 2)
        self.assertEqual(total, 20)
        self.assertEqual(record["files"], 2)
        self.assertEqual(record["bytes"], 20)
        expected_roots = [str(self.base / "T"), str(self.base / "T" / "sub")]
        self.assertEqual(roots, expected_roots)
        self.assertEqual(record["roots"], expected_roots)

    def test_inner_root_given_first_is_walked_through_the_outer_root(self):
        outer_file = self.make("O/a.bin", 50)
        inner_file = self.make("O/m/n/f.bin", 50)
        other = self.make("O/m/n/g.bin", 4)

        def fake(path):
            real = os.lstat(path)
            linked = path in (str(outer_file), str(inner_file))
            return SimpleNamespace(
                st_size=real.st_size, st_blocks=10 if linked else 2, st_mtime=real.st_mtime,
                st_dev=real.st_dev, st_ino=8_888 if linked else real.st_ino,
                st_nlink=2 if linked else 1,
            )

        progress_calls = []
        record = scan(
            self.connection, [self.base / "O" / "m" / "n", self.base / "O"], device="inner-first",
            stat=fake, progress=lambda *v: progress_calls.append(v),
        )
        count, total, roots, files, space = self.rows("inner-first")
        self.assertEqual(dict(space), {str(outer_file): 5120, str(inner_file): 0, str(other): 1024})
        self.assertEqual(len(space), 3)
        self.assertEqual(len(files), 3)
        self.assertEqual(count, 3)
        self.assertEqual(total, 104)
        self.assertEqual(progress_calls[-1][:2], (3, 104))
        self.assertEqual(record["roots"], [str(self.base / "O" / "m" / "n"), str(self.base / "O")])

    def test_same_root_twice_and_relative_spelling_count_once(self):
        a = self.make("Q/a.bin", 9)
        b = self.make("Q/d/b.bin", 6)
        spelled = str(self.base / "Q" / "d" / ".." )
        record = scan(self.connection, [self.base / "Q", self.base / "Q", spelled], device="dup", stat=blocks_stat(1))
        count, total, roots, files, space = self.rows("dup")
        self.assertEqual(files, [(str(a), 9), (str(b), 6)])
        self.assertEqual(space, [(str(a), 512), (str(b), 512)])
        self.assertEqual(count, 2)
        self.assertEqual(total, 15)
        self.assertEqual(len(record["roots"]), 3)
        self.assertEqual(set(record["roots"]), {str(self.base / "Q")})

    def test_sibling_whose_name_starts_like_another_root_is_still_walked(self):
        one = self.make("data/one.bin", 3)
        two = self.make("data-2/two.bin", 5)
        three = self.make("data2/three.bin", 8)
        record = scan(
            self.connection, [self.base / "data", self.base / "data-2", self.base / "data2"],
            device="siblings", stat=blocks_stat(2),
        )
        count, total, roots, files, space = self.rows("siblings")
        self.assertEqual(dict(files), {str(one): 3, str(two): 5, str(three): 8})
        self.assertEqual(len(files), 3)
        self.assertEqual(dict(space), {str(one): 1024, str(two): 1024, str(three): 1024})
        self.assertEqual(len(space), 3)
        self.assertEqual(record["files"], 3)
        self.assertEqual(total, 16)


class FileSpaceRowsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.connection = open_index(self.base / "idx" / "index.db")
        self.root = self.base / "home"
        for i in range(3):
            d = self.root / ("dir%d" % i)
            d.mkdir(parents=True)
            for j in range(4):
                (d / ("f%d.bin" % j)).write_bytes(b"h" * (i + j + 1))
        self.other_root = self.base / "phone"
        self.other_root.mkdir()
        (self.other_root / "pic.jpg").write_bytes(b"p" * 77)

    def tearDown(self):
        self.connection.close()
        self.temporary.cleanup()

    def all_space(self):
        return sorted(self.connection.execute("SELECT scan_id, path, disk_bytes FROM file_space"))

    def ids(self, device):
        return [r[0] for r in self.connection.execute("SELECT id FROM scans WHERE device = ?", (device,))]

    def test_every_files_row_has_one_space_row_written_in_the_same_batches(self):
        big = self.base / "many"
        for i in range(6):
            d = big / ("p%d" % i)
            d.mkdir(parents=True)
            for j in range(900):
                (d / ("x%03d" % j)).write_bytes(b"")
        checks = []

        def progress(n, total, last):
            sid = self.connection.execute("SELECT max(id) FROM scans").fetchone()[0]
            f = self.connection.execute("SELECT count(*) FROM files WHERE scan_id = ?", (sid,)).fetchone()[0]
            s = self.connection.execute("SELECT count(*) FROM file_space WHERE scan_id = ?", (sid,)).fetchone()[0]
            checks.append((n, f, s))

        record = scan(self.connection, [big], device="bulk", stat=blocks_stat(1), progress=progress)
        self.assertEqual(record["files"], 5400)
        self.assertGreaterEqual(len(checks), 1)
        for n, f, s in checks:
            self.assertEqual(f, n)
            self.assertEqual(s, n)
        sid = self.ids("bulk")[0]
        missing = self.connection.execute(
            "SELECT count(*) FROM files f LEFT JOIN file_space s ON s.scan_id = f.scan_id AND s.path = f.path"
            " WHERE f.scan_id = ? AND s.path IS NULL", (sid,)
        ).fetchone()[0]
        self.assertEqual(missing, 0)
        self.assertEqual(
            self.connection.execute("SELECT count(*), sum(disk_bytes) FROM file_space WHERE scan_id = ?", (sid,)).fetchone(),
            (5400, 5400 * 512),
        )

    def test_new_scan_replaces_old_space_rows_and_failure_keeps_them(self):
        scan(self.connection, [self.root], device="laptop", stat=blocks_stat(4))
        scan(self.connection, [self.other_root], device="phone", stat=blocks_stat(6))
        phone_rows = [r for r in self.all_space() if r[0] in self.ids("phone")]
        self.assertEqual(phone_rows, [(self.ids("phone")[0], str(self.other_root / "pic.jpg"), 3072)])
        old_laptop = self.ids("laptop")
        self.assertEqual(len([r for r in self.all_space() if r[0] in old_laptop]), 12)

        scan(self.connection, [self.root], device="laptop", stat=blocks_stat(9))
        new_laptop = self.ids("laptop")
        self.assertEqual(len(new_laptop), 1)
        self.assertNotIn(new_laptop[0], old_laptop)
        laptop_rows = [r for r in self.all_space() if r[0] not in self.ids("phone")]
        self.assertEqual(len(laptop_rows), 12)
        self.assertTrue(all(r[0] == new_laptop[0] and r[2] == 4608 for r in laptop_rows))
        self.assertEqual([r for r in self.all_space() if r[0] in self.ids("phone")], phone_rows)

        before = self.all_space()
        (self.root / "dir1" / "extra.bin").write_bytes(b"e" * 5)

        def boom(*unused):
            raise RuntimeError("stop the scan")

        with self.assertRaisesRegex(RuntimeError, "stop the scan"):
            scan(self.connection, [self.root], device="laptop", stat=blocks_stat(1), progress=boom)
        self.assertEqual(self.all_space(), before)
        self.assertEqual(self.ids("laptop"), new_laptop)

        def failing_stat(path):
            raise_on = str(self.root / "dir2" / "f3.bin")
            if path == raise_on:
                raise RuntimeError("stat exploded")
            return blocks_stat(2)(path)

        with self.assertRaisesRegex(RuntimeError, "stat exploded"):
            scan(self.connection, [self.root], device="laptop", stat=failing_stat)
        self.assertEqual(self.all_space(), before)

        scan(self.connection, [self.other_root], device="phone", stat=blocks_stat(1))
        laptop_after = [r for r in self.all_space() if r[0] in new_laptop]
        self.assertEqual(laptop_after, [r for r in before if r[0] in new_laptop])
        self.assertEqual(
            [r[1:] for r in self.all_space() if r[0] in self.ids("phone")],
            [(str(self.other_root / "pic.jpg"), 512)],
        )

    def test_scanning_with_hard_links_changes_nothing_on_disk(self):
        os.link(self.root / "dir0" / "f0.bin", self.root / "dir2" / "twin.bin")
        os.link(self.root / "dir0" / "f0.bin", self.root / "zz-twin.bin")

        def snapshot():
            result = {}
            for current, dirs, names in os.walk(self.root):
                info = os.lstat(current)
                result[current] = ("dir", info.st_mtime_ns, info.st_mode)
                for name in names:
                    p = os.path.join(current, name)
                    info = os.lstat(p)
                    with open(p, "rb") as handle:
                        content = handle.read()
                    result[p] = (info.st_size, info.st_mtime_ns, info.st_mode, info.st_nlink, info.st_ino, content)
            return result

        before = snapshot()
        scan(self.connection, [self.root, self.root / "dir2"], device="ro")
        self.assertEqual(snapshot(), before)
        sid = self.ids("ro")[0]
        space = dict(self.connection.execute("SELECT path, disk_bytes FROM file_space WHERE scan_id = ?", (sid,)))
        self.assertEqual(space[str(self.root / "zz-twin.bin")], os.lstat(self.root / "zz-twin.bin").st_blocks * 512)
        self.assertEqual(space[str(self.root / "dir0" / "f0.bin")], 0)
        self.assertEqual(space[str(self.root / "dir2" / "twin.bin")], 0)
        self.assertEqual(len(space), 14)


if __name__ == "__main__":
    unittest.main()
