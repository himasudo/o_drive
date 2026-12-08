"""Walk folders and record their files in the index. Only reads the disk."""

import json
import os
import time

from . import disks as disks_mod

BATCH = 2000


def _walk(roots, counters):
    stack = list(reversed(roots))
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                entries = list(it)
        except OSError:
            counters["unreadable"] += 1
            continue
        for e in entries:
            try:
                if e.is_symlink():
                    continue
                if e.is_dir(follow_symlinks=False):
                    stack.append(e.path)
                elif e.is_file(follow_symlinks=False):
                    st = e.stat(follow_symlinks=False)
                    yield e.path, st.st_size, int(st.st_mtime)
            except OSError:
                continue


def scan(conn, roots, *, device, clock=time.time, progress=None):
    roots = [os.path.abspath(r) for r in roots]
    for r in roots:
        if not os.path.exists(r):
            raise FileNotFoundError("Folder not found: %s. Check the path and try again." % r)
    started = clock()
    counters = {"unreadable": 0}
    try:
        old = [r[0] for r in conn.execute("SELECT id FROM scans WHERE device = ?", (device,))]
        scan_id = conn.execute(
            "INSERT INTO scans (device, roots, started_at, duration_seconds, files, bytes, unreadable_dirs)"
            " VALUES (?, ?, ?, 0, 0, 0, 0)",
            (device, json.dumps(roots), started),
        ).lastrowid
        n = total = 0
        batch = []
        last = roots[0] if roots else ""

        def flush():
            conn.executemany("INSERT OR REPLACE INTO files VALUES (?, ?, ?, ?)", batch)
            batch.clear()
            if progress:
                progress(n, total, last)

        for path, size, mtime in _walk(roots, counters):
            batch.append((scan_id, path, size, mtime))
            n += 1
            total += size
            last = path
            if len(batch) >= BATCH:
                flush()
        flush()
        fs = disks_mod.filesystems(roots)
        conn.executemany(
            "INSERT INTO disks VALUES (?, ?, ?, ?, ?)",
            [(scan_id, d["mount"], d["size"], d["used"], d["free"]) for d in fs],
        )
        duration = clock() - started
        conn.execute(
            "UPDATE scans SET duration_seconds = ?, files = ?, bytes = ?, unreadable_dirs = ? WHERE id = ?",
            (duration, n, total, counters["unreadable"], scan_id),
        )
        for table in ("files", "disks"):
            conn.executemany("DELETE FROM %s WHERE scan_id = ?" % table, [(i,) for i in old])
        conn.executemany("DELETE FROM scans WHERE id = ?", [(i,) for i in old])
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return {
        "device": device,
        "roots": roots,
        "started_at": started,
        "duration_seconds": duration,
        "files": n,
        "bytes": total,
        "unreadable_dirs": counters["unreadable"],
    }
