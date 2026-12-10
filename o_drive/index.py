"""The SQLite index: where it lives, its schema and the questions asked of it."""

import json
import os
import pathlib
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS scans (
    id INTEGER PRIMARY KEY,
    device TEXT NOT NULL,
    roots TEXT NOT NULL,
    started_at REAL NOT NULL,
    duration_seconds REAL NOT NULL,
    files INTEGER NOT NULL,
    bytes INTEGER NOT NULL,
    unreadable_dirs INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS files (
    scan_id INTEGER NOT NULL,
    path TEXT NOT NULL,
    size INTEGER NOT NULL,
    mtime REAL NOT NULL,
    PRIMARY KEY (scan_id, path)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS file_space (
    scan_id INTEGER NOT NULL,
    path TEXT NOT NULL,
    disk_bytes INTEGER NOT NULL,
    PRIMARY KEY (scan_id, path)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS disks (
    scan_id INTEGER NOT NULL,
    mount TEXT NOT NULL,
    size INTEGER NOT NULL,
    used INTEGER NOT NULL,
    free INTEGER NOT NULL
);
"""


def default_index_path(environ=None):
    environ = os.environ if environ is None else environ
    base = environ.get("XDG_DATA_HOME")
    if not base:
        base = os.path.join(environ["HOME"], ".local", "share")
    return pathlib.Path(base) / "o_drive" / "index.db"


def open_index(path):
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Create the file ourselves so it is never briefly readable by others.
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        os.fchmod(fd, 0o600)
    finally:
        os.close(fd)
    conn = sqlite3.connect(path, timeout=5)
    # WAL lets readers work while a scan writes; it is stored in the file.
    conn.execute("PRAGMA journal_mode=WAL").fetchone()
    conn.executescript(SCHEMA)
    return conn


_SCAN_COLS = "id, device, roots, started_at, duration_seconds, files, bytes, unreadable_dirs"


def _scan_row(conn, device):
    return conn.execute(
        "SELECT %s FROM scans WHERE device = ? ORDER BY id DESC LIMIT 1" % _SCAN_COLS, (device,)
    ).fetchone()


def _record(row):
    return {
        "device": row[1],
        "roots": json.loads(row[2]),
        "started_at": row[3],
        "duration_seconds": row[4],
        "files": row[5],
        "bytes": row[6],
        "unreadable_dirs": row[7],
    }


def devices(conn):
    return [r[0] for r in conn.execute("SELECT DISTINCT device FROM scans ORDER BY device")]


def latest_scan(conn, device):
    row = _scan_row(conn, device)
    return _record(row) if row else None


def files(conn, device):
    row = _scan_row(conn, device)
    if not row:
        return
    cur = conn.execute("SELECT path, size, mtime FROM files WHERE scan_id = ? ORDER BY path", (row[0],))
    for r in cur:
        yield (r[0], r[1], r[2])


def disks(conn, device):
    row = _scan_row(conn, device)
    if not row:
        return []
    cur = conn.execute("SELECT mount, size, used, free FROM disks WHERE scan_id = ?", (row[0],))
    return [{"mount": m, "size": s, "used": u, "free": f} for m, s, u, f in cur]


def _subfolder_totals(conn, scan_id, parent, totals):
    prefix = parent.rstrip("/") + "/"
    cur = conn.execute(
        "SELECT path, size FROM files WHERE scan_id = ? AND path >= ? AND path < ?",
        (scan_id, prefix, prefix[:-1] + "0"),
    )
    for path, size in cur:
        head, sep, _ = path[len(prefix):].partition("/")
        if sep:
            key = prefix + head
            totals[key] = totals.get(key, 0) + size


def folders(conn, device, parent=None, limit=20):
    row = _scan_row(conn, device)
    if not row:
        return []
    parents = json.loads(row[2]) if parent is None else [parent]
    totals = {}
    for p in parents:
        _subfolder_totals(conn, row[0], p, totals)
    ranked = sorted(totals.items(), key=lambda kv: (-kv[1], kv[0]))
    return ranked[:limit]
