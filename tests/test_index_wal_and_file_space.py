import json
import os
import sqlite3
import stat
import tempfile
import time
import unittest
from pathlib import Path

from o_drive import index

OLD_SCHEMA = """
CREATE TABLE scans (
    id INTEGER PRIMARY KEY,
    device TEXT NOT NULL,
    roots TEXT NOT NULL,
    started_at REAL NOT NULL,
    duration_seconds REAL NOT NULL,
    files INTEGER NOT NULL,
    bytes INTEGER NOT NULL,
    unreadable_dirs INTEGER NOT NULL
);
CREATE TABLE files (
    scan_id INTEGER NOT NULL,
    path TEXT NOT NULL,
    size INTEGER NOT NULL,
    mtime REAL NOT NULL,
    PRIMARY KEY (scan_id, path)
) WITHOUT ROWID;
CREATE TABLE disks (
    scan_id INTEGER NOT NULL,
    mount TEXT NOT NULL,
    size INTEGER NOT NULL,
    used INTEGER NOT NULL,
    free INTEGER NOT NULL
);
"""

SCAN_COLUMNS = [
    "id", "device", "roots", "started_at", "duration_seconds", "files", "bytes", "unreadable_dirs",
]


def _columns(connection, table):
    return [row[1] for row in connection.execute("PRAGMA table_info(%s)" % table)]


def _schema(connection):
    return sorted(connection.execute("SELECT type, name, tbl_name, sql FROM sqlite_master"), key=repr)


def _dump(connection):
    return {
        "scans": sorted(connection.execute("SELECT * FROM scans")),
        "files": sorted(connection.execute("SELECT * FROM files")),
        "disks": sorted(connection.execute("SELECT * FROM disks")),
    }


def _answers(connection, names):
    return {
        "devices": index.devices(connection),
        "latest": {name: index.latest_scan(connection, name) for name in names},
        "files": {name: list(index.files(connection, name)) for name in names},
    }


class OpenIndexSettingsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def test_new_index_waits_for_locks_uses_wal_and_stays_private(self):
        path = self.base / "deep" / "store" / "idx.sqlite"
        old_umask = os.umask(0o022)
        try:
            connection = index.open_index(path)
        finally:
            os.umask(old_umask)
        try:
            self.assertEqual(connection.execute("PRAGMA busy_timeout").fetchone()[0], 5000)
            self.assertEqual(connection.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            connection.execute(
                "INSERT INTO scans VALUES (NULL, ?, ?, ?, ?, ?, ?, ?)",
                ("tablet", json.dumps(["/t"]), 12.5, 0.75, 1, 333, 2),
            )
            connection.commit()
        finally:
            connection.close()
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

        again = index.open_index(path)
        try:
            self.assertEqual(again.execute("PRAGMA busy_timeout").fetchone()[0], 5000)
            self.assertEqual(again.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")
            self.assertEqual(index.devices(again), ["tablet"])
        finally:
            again.close()
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_file_space_table_shape_and_old_tables_keep_their_columns(self):
        connection = index.open_index(self.base / "shape.db")
        try:
            info = {
                row[1]: (row[2].upper(), row[3], row[5])
                for row in connection.execute("PRAGMA table_info(file_space)")
            }
            self.assertEqual(
                info,
                {
                    "scan_id": ("INTEGER", 1, 1),
                    "path": ("TEXT", 1, 2),
                    "disk_bytes": ("INTEGER", 1, 0),
                },
            )
            self.assertEqual(_columns(connection, "file_space"), ["scan_id", "path", "disk_bytes"])
            with self.assertRaises(sqlite3.OperationalError):
                connection.execute("SELECT rowid FROM file_space").fetchall()

            self.assertEqual(_columns(connection, "files"), ["scan_id", "path", "size", "mtime"])
            self.assertEqual(_columns(connection, "scans"), SCAN_COLUMNS)

            scan_id = connection.execute(
                "INSERT INTO scans VALUES (NULL, ?, ?, ?, ?, ?, ?, ?)",
                ("laptop-z", json.dumps(["/srv"]), 777.0, 3.5, 2, 9001, 0),
            ).lastrowid
            connection.execute("INSERT INTO files VALUES (?, ?, ?, ?)", (scan_id, "/srv/a/x.bin", 9000, 11.0))
            connection.execute("INSERT INTO files VALUES (?, ?, ?, ?)", (scan_id, "/srv/b.txt", 1, 12.0))
            connection.execute(
                "INSERT INTO file_space (scan_id, path, disk_bytes) VALUES (?, ?, ?)",
                (scan_id, "/srv/a/x.bin", 12288),
            )
            connection.execute(
                "INSERT INTO file_space (scan_id, path, disk_bytes) VALUES (?, ?, ?)",
                (scan_id + 1, "/srv/a/x.bin", 0),
            )
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    "INSERT INTO file_space (scan_id, path, disk_bytes) VALUES (?, ?, ?)",
                    (scan_id, "/srv/a/x.bin", 4096),
                )
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    "INSERT INTO file_space (scan_id, path, disk_bytes) VALUES (?, ?, ?)",
                    (scan_id, "/srv/b.txt", None),
                )
            connection.commit()

            self.assertEqual(
                index.latest_scan(connection, "laptop-z"),
                {
                    "device": "laptop-z",
                    "roots": ["/srv"],
                    "started_at": 777.0,
                    "duration_seconds": 3.5,
                    "files": 2,
                    "bytes": 9001,
                    "unreadable_dirs": 0,
                },
            )
            self.assertEqual(
                list(index.files(connection, "laptop-z")),
                [("/srv/a/x.bin", 9000, 11.0), ("/srv/b.txt", 1, 12.0)],
            )
            self.assertEqual(
                sorted(connection.execute("SELECT scan_id, path, disk_bytes FROM file_space")),
                [(scan_id, "/srv/a/x.bin", 12288), (scan_id + 1, "/srv/a/x.bin", 0)],
            )
        finally:
            connection.close()


class OldIndexUpgradeTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.path = Path(self.temporary.name) / "legacy" / "index.db"
        self.path.parent.mkdir()
        old = sqlite3.connect(self.path)
        old.executescript(OLD_SCHEMA)
        rows = [
            ("pixel-7", ["/sdcard"], 100.0, 1.0, 2, 30, 0),
            ("arch-box", ["/home/u", "/opt"], 150.0, 2.0, 3, 600, 1),
            ("pixel-7", ["/sdcard"], 200.0, 1.5, 3, 45, 4),
        ]
        ids = [
            old.execute(
                "INSERT INTO scans VALUES (NULL, ?, ?, ?, ?, ?, ?, ?)",
                (device, json.dumps(roots), *rest),
            ).lastrowid
            for device, roots, *rest in rows
        ]
        file_rows = [
            (ids[0], "/sdcard/DCIM/a.jpg", 10, 1.0),
            (ids[0], "/sdcard/old.apk", 20, 2.0),
            (ids[1], "/home/u/z.iso", 500, 3.0),
            (ids[1], "/home/u/docs/r.pdf", 99, 4.25),
            (ids[1], "/opt/tool/bin", 1, 5.0),
            (ids[2], "/sdcard/DCIM/b.jpg", 15, 6.0),
            (ids[2], "/sdcard/Music/s.mp3", 25, 7.0),
            (ids[2], "/sdcard/DCIM/a.jpg", 5, 8.0),
        ]
        old.executemany("INSERT INTO files VALUES (?, ?, ?, ?)", file_rows)
        old.execute("INSERT INTO disks VALUES (?, ?, ?, ?, ?)", (ids[1], "/", 1000, 600, 400))
        old.commit()
        self.journal_before = old.execute("PRAGMA journal_mode").fetchone()[0].lower()
        self.names = ["pixel-7", "arch-box", "never-seen"]
        self.dump_before = _dump(old)
        self.answers_before = _answers(old, self.names)
        old.close()
        os.chmod(self.path, 0o600)

    def tearDown(self):
        self.temporary.cleanup()

    def test_old_index_is_upgraded_in_place(self):
        self.assertNotEqual(self.journal_before, "wal")
        connection = index.open_index(self.path)
        try:
            self.assertEqual(_dump(connection), self.dump_before)
            self.assertEqual(len(self.dump_before["scans"]), 3)
            self.assertEqual(len(self.dump_before["files"]), 8)
            self.assertEqual(_answers(connection, self.names), self.answers_before)
            self.assertEqual(index.latest_scan(connection, "pixel-7")["started_at"], 200.0)
            self.assertEqual(
                list(index.files(connection, "pixel-7")),
                [("/sdcard/DCIM/a.jpg", 5, 8.0), ("/sdcard/DCIM/b.jpg", 15, 6.0), ("/sdcard/Music/s.mp3", 25, 7.0)],
            )
            self.assertEqual(_columns(connection, "file_space"), ["scan_id", "path", "disk_bytes"])
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM file_space").fetchone()[0], 0)
            self.assertEqual(_columns(connection, "files"), ["scan_id", "path", "size", "mtime"])
            self.assertEqual(_columns(connection, "scans"), SCAN_COLUMNS)
            self.assertEqual(connection.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")
        finally:
            connection.close()

        plain = sqlite3.connect(self.path)
        try:
            self.assertEqual(plain.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")
        finally:
            plain.close()
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

    def test_opening_twice_changes_nothing(self):
        first = index.open_index(self.path)
        schema_after_first = _schema(first)
        dump_after_first = _dump(first)
        answers_after_first = _answers(first, self.names)
        first.close()

        second = index.open_index(self.path)
        try:
            self.assertEqual(_schema(second), schema_after_first)
            self.assertEqual(_dump(second), dump_after_first)
            self.assertEqual(_dump(second), self.dump_before)
            self.assertEqual(_answers(second, self.names), answers_after_first)
            self.assertEqual(second.execute("SELECT COUNT(*) FROM file_space").fetchone()[0], 0)
            self.assertEqual(second.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")
            names = [row[1] for row in second.execute("SELECT type, name FROM sqlite_master WHERE type = 'table'")]
            self.assertEqual(sorted(names), ["disks", "file_space", "files", "scans"])
        finally:
            second.close()


class ReadWhileWritingTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.path = Path(self.temporary.name) / "shared.db"
        seed = index.open_index(self.path)
        scan_id = seed.execute(
            "INSERT INTO scans VALUES (NULL, ?, ?, ?, ?, ?, ?, ?)",
            ("galaxy", json.dumps(["/store"]), 500.0, 2.0, 3, 70, 0),
        ).lastrowid
        seed.executemany(
            "INSERT INTO files VALUES (?, ?, ?, ?)",
            [
                (scan_id, "/store/pics/one.png", 40, 1.0),
                (scan_id, "/store/pics/two.png", 20, 2.0),
                (scan_id, "/store/vids/clip.mp4", 10, 3.0),
            ],
        )
        seed.commit()
        seed.close()

    def tearDown(self):
        self.temporary.cleanup()

    def _committed_view(self, connection):
        return (
            index.devices(connection),
            index.latest_scan(connection, "galaxy"),
            list(index.files(connection, "galaxy")),
            index.folders(connection, "galaxy"),
            index.latest_scan(connection, "newcomer"),
            list(index.files(connection, "newcomer")),
            index.folders(connection, "newcomer"),
        )

    def test_reader_sees_last_committed_data_while_a_writer_holds_a_transaction(self):
        writer = index.open_index(self.path)
        reader = None
        try:
            if not writer.in_transaction:
                writer.execute("BEGIN")
            newer = writer.execute(
                "INSERT INTO scans VALUES (NULL, ?, ?, ?, ?, ?, ?, ?)",
                ("galaxy", json.dumps(["/store"]), 900.0, 4.0, 2, 5000, 1),
            ).lastrowid
            writer.executemany(
                "INSERT INTO files VALUES (?, ?, ?, ?)",
                [(newer, "/store/zip/big.zip", 4000, 9.0), (newer, "/store/pics/three.png", 1000, 9.5)],
            )
            # Enough rows to overflow the writer's page cache, so the change
            # reaches the database file while still uncommitted.
            other = writer.execute(
                "INSERT INTO scans VALUES (NULL, ?, ?, ?, ?, ?, ?, ?)",
                ("newcomer", json.dumps(["/n"]), 950.0, 1.0, 30000, 30000, 0),
            ).lastrowid
            writer.executemany(
                "INSERT INTO files VALUES (?, ?, ?, ?)",
                (
                    (other, "/n/d%03d/%s-%06d.dat" % (i % 300, "q" * 60, i), 1, 0.0)
                    for i in range(30000)
                ),
            )
            self.assertTrue(writer.in_transaction)

            started = time.monotonic()
            reader = index.open_index(self.path)
            before = self._committed_view(reader)
            self.assertLess(time.monotonic() - started, 4.0)

            self.assertEqual(before[0], ["galaxy"])
            self.assertEqual(before[1]["started_at"], 500.0)
            self.assertEqual(before[1]["bytes"], 70)
            self.assertEqual(
                before[2],
                [
                    ("/store/pics/one.png", 40, 1.0),
                    ("/store/pics/two.png", 20, 2.0),
                    ("/store/vids/clip.mp4", 10, 3.0),
                ],
            )
            self.assertEqual(before[3], [("/store/pics", 60), ("/store/vids", 10)])
            self.assertIsNone(before[4])
            self.assertEqual(before[5], [])
            self.assertEqual(before[6], [])

            writer.commit()
            if getattr(writer, "autocommit", None) is True and writer.in_transaction:
                writer.execute("COMMIT")

            after = self._committed_view(reader)
            self.assertEqual(after[0], ["galaxy", "newcomer"])
            self.assertEqual(after[1]["started_at"], 900.0)
            self.assertEqual(after[1]["unreadable_dirs"], 1)
            self.assertEqual(
                after[2],
                [("/store/pics/three.png", 1000, 9.5), ("/store/zip/big.zip", 4000, 9.0)],
            )
            self.assertEqual(after[3], [("/store/zip", 4000), ("/store/pics", 1000)])
            self.assertEqual(after[4]["files"], 30000)
            self.assertEqual(len(after[5]), 30000)
            self.assertEqual(len(after[6]), 20)
            self.assertEqual(after[6][0], ("/n/d000", 100))
        finally:
            if reader is not None:
                reader.close()
            writer.close()


if __name__ == "__main__":
    unittest.main()
