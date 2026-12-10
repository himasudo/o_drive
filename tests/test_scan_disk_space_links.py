import os
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

from o_drive.index import open_index
from o_drive.scan import scan


class FakeStat:
    """Wraps os.lstat; per-path overrides replace st_blocks, st_nlink, st_ino and friends."""

    def __init__(self, overrides=None, default_blocks=None, fail=()):
        self.overrides = {str(k): v for k, v in (overrides or {}).items()}
        self.default_blocks = default_blocks
        self.fail = {str(p) for p in fail}
        self.calls = []

    def __call__(self, path):
        self.calls.append(path)
        if path in self.fail:
            raise PermissionError("denied for test: %s" % path)
        real = os.lstat(path)
        values = {
            "st_size": real.st_size,
            "st_blocks": real.st_blocks if self.default_blocks is None else self.default_blocks,
            "st_mtime": real.st_mtime,
            "st_dev": real.st_dev,
            "st_ino": real.st_ino,
            "st_nlink": real.st_nlink,
        }
        values.update(self.overrides.get(path, {}))
        return SimpleNamespace(**values)


class ScanDiskSpaceTests(unittest.TestCase):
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
        path.write_bytes(b"q" * size)
        return path

    def scan_id(self, device):
        return self.connection.execute(
            "SELECT id FROM scans WHERE device = ? ORDER BY id DESC LIMIT 1", (device,)
        ).fetchone()[0]

    def space(self, device):
        sid = self.scan_id(device)
        return dict(self.connection.execute("SELECT path, disk_bytes FROM file_space WHERE scan_id = ?", (sid,)))

    def sizes(self, device):
        sid = self.scan_id(device)
        return dict(self.connection.execute("SELECT path, size FROM files WHERE scan_id = ?", (sid,)))

    def test_stat_called_once_per_regular_file_with_a_str_path(self):
        root = self.base / "box"
        files = [
            self.make("box/k1.dat", 3),
            self.make("box/inner/k2.dat", 5),
            self.make("box/inner/deeper/k3.dat", 7),
            self.make("box/other/k4.dat", 11),
        ]
        (root / "inner" / "to-k1").symlink_to(files[0])
        (root / "dir-link").symlink_to(root / "other", target_is_directory=True)
        fake = FakeStat(default_blocks=16)
        record = scan(self.connection, [root], device="calls", stat=fake)
        self.assertTrue(all(type(p) is str for p in fake.calls), fake.calls)
        counted = Counter(fake.calls)
        for f in files:
            self.assertEqual(counted[str(f)], 1, str(f))
        self.assertEqual(counted[str(root / "inner" / "to-k1")], 0)
        self.assertEqual(counted[str(root / "dir-link" / "k4.dat")], 0)
        self.assertEqual(record["files"], 4)
        self.assertEqual(set(self.space("calls")), {str(f) for f in files})

    def test_disk_bytes_is_blocks_times_512_and_size_stays_apparent(self):
        huge = self.make("vm/huge.img", 40)
        sparse = self.make("vm/sparse.raw", 9000)
        small = self.make("vm/sub/note.txt", 3)
        fake = FakeStat({
            huge: {"st_size": 500_000_000_000, "st_blocks": 488_282},
            sparse: {"st_blocks": 0},
            small: {"st_blocks": 7},
        })
        progress_calls = []
        record = scan(
            self.connection, [self.base / "vm"], device="vm-host", stat=fake,
            progress=lambda *v: progress_calls.append(v),
        )
        self.assertEqual(self.space("vm-host"), {
            str(huge): 250_000_384,
            str(sparse): 0,
            str(small): 3584,
        })
        self.assertEqual(self.sizes("vm-host"), {
            str(huge): 500_000_000_000,
            str(sparse): 9000,
            str(small): 3,
        })
        self.assertEqual(record["bytes"], 500_000_009_003)
        self.assertEqual(record["files"], 3)
        self.assertEqual(progress_calls[-1][:2], (3, 500_000_009_003))

    def test_stat_failure_skips_the_file_in_both_tables(self):
        good = self.make("mixed/good.bin", 21)
        bad = self.make("mixed/bad.bin", 50)
        later = self.make("mixed/zz/later.bin", 8)
        fake = FakeStat({good: {"st_blocks": 2}, later: {"st_blocks": 9}}, fail=[bad])
        record = scan(self.connection, [self.base / "mixed"], device="mixed", stat=fake)
        self.assertEqual(record["files"], 2)
        self.assertEqual(record["bytes"], 29)
        self.assertEqual(self.space("mixed"), {str(good): 1024, str(later): 4608})
        self.assertEqual(set(self.sizes("mixed")), {str(good), str(later)})

    def test_files_of_a_folder_come_before_its_subfolders(self):
        z = self.make("R/z.bin", 100)
        x = self.make("R/a/x.bin", 60)
        link = {"st_nlink": 2, "st_ino": 777_001, "st_blocks": 40}
        fake = FakeStat({z: link, x: link}, default_blocks=1)
        record = scan(self.connection, [self.base / "R"], device="order1", stat=fake)
        self.assertEqual(self.space("order1"), {str(z): 20480, str(x): 0})
        self.assertEqual(self.sizes("order1"), {str(z): 100, str(x): 60})
        self.assertEqual(record["bytes"], 160)

    def test_subfolders_are_walked_depth_first_in_name_order(self):
        deep = self.make("W/a/deep/k.bin", 4)
        side = self.make("W/b/k.bin", 4)
        link = {"st_nlink": 3, "st_ino": 424_242, "st_blocks": 5}
        fake = FakeStat({deep: link, side: link}, default_blocks=1)
        scan(self.connection, [self.base / "W"], device="order2", stat=fake)
        self.assertEqual(self.space("order2"), {str(deep): 2560, str(side): 0})

    def test_name_order_is_plain_string_order(self):
        upper = self.make("N/Zeta.bin", 2)
        lower = self.make("N/alpha.bin", 2)
        ten = self.make("N/d10/f", 2)
        nine = self.make("N/d9/f", 2)
        one = {"st_nlink": 2, "st_ino": 1_000_001, "st_blocks": 3}
        two = {"st_nlink": 2, "st_ino": 1_000_002, "st_blocks": 6}
        fake = FakeStat({lower: one, upper: one, nine: two, ten: two}, default_blocks=1)
        scan(self.connection, [self.base / "N"], device="names", stat=fake)
        self.assertEqual(self.space("names"), {
            str(upper): 1536, str(lower): 0,
            str(ten): 3072, str(nine): 0,
        })

    def test_roots_are_walked_in_the_order_given(self):
        first = self.make("aaa/p.bin", 30)
        second = self.make("bbb/q.bin", 30)
        link = {"st_nlink": 2, "st_ino": 31_337, "st_blocks": 12}
        fake = FakeStat({first: link, second: link}, default_blocks=1)
        record = scan(self.connection, [self.base / "bbb", self.base / "aaa"], device="roots", stat=fake)
        self.assertEqual(self.space("roots"), {str(second): 6144, str(first): 0})
        self.assertEqual(record["files"], 2)
        self.assertEqual(record["bytes"], 60)

    def test_same_inode_on_another_device_or_single_link_is_counted_again(self):
        a = self.make("D/a.bin", 1)
        b = self.make("D/b.bin", 1)
        c = self.make("D/c.bin", 1)
        d = self.make("D/d.bin", 1)
        e = self.make("D/e.bin", 1)
        fake = FakeStat({
            a: {"st_nlink": 2, "st_ino": 55, "st_dev": 901, "st_blocks": 8},
            b: {"st_nlink": 2, "st_ino": 55, "st_dev": 902, "st_blocks": 8},
            c: {"st_nlink": 2, "st_ino": 55, "st_dev": 901, "st_blocks": 8},
            d: {"st_nlink": 1, "st_ino": 66, "st_dev": 901, "st_blocks": 2},
            e: {"st_nlink": 1, "st_ino": 66, "st_dev": 901, "st_blocks": 2},
        })
        scan(self.connection, [self.base / "D"], device="devs", stat=fake)
        self.assertEqual(self.space("devs"), {
            str(a): 4096, str(b): 4096, str(c): 0, str(d): 1024, str(e): 1024,
        })

    def test_link_memory_is_per_scan(self):
        a = self.make("S/a.bin", 1)
        b = self.make("S/b.bin", 1)
        link = {"st_nlink": 2, "st_ino": 9_090, "st_blocks": 4}
        scan(self.connection, [self.base / "S"], device="one", stat=FakeStat({a: link, b: link}))
        scan(self.connection, [self.base / "S"], device="two", stat=FakeStat({b: link}, default_blocks=1))
        self.assertEqual(self.space("one"), {str(a): 2048, str(b): 0})
        self.assertEqual(self.space("two"), {str(a): 512, str(b): 2048})

    def test_real_hard_links_with_default_stat(self):
        root = self.base / "real"
        first = self.make("real/B.bin", 10000)
        os.link(first, root / "a.bin")
        alone = self.make("real/sub/alone.bin", 5000)
        os.link(first, root / "sub" / "c.bin")
        record = scan(self.connection, [root], device="real")
        self.assertEqual(self.space("real"), {
            str(first): os.lstat(first).st_blocks * 512,
            str(root / "a.bin"): 0,
            str(root / "sub" / "c.bin"): 0,
            str(alone): os.lstat(alone).st_blocks * 512,
        })
        self.assertEqual(record["files"], 4)
        self.assertEqual(record["bytes"], 35000)


if __name__ == "__main__":
    unittest.main()
