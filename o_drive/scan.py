"""Walk folders and record their files in the index. Only reads the disk."""

import json
import os
import time

from . import disks as disks_mod

BATCH = 2000


def _outermost(roots):
    """Roots not equal to, or inside, an earlier-kept or other root."""
    keep = []
    for i, r in enumerate(roots):
        inside = False
        for j, o in enumerate(roots):
            if i == j:
                continue
            within = r == o or r.startswith(o.rstrip(os.sep) + os.sep)
            # For equal roots, only the first one is kept.
            if within and (r != o or j < i):
                inside = True
                break
        if not inside:
            keep.append(r)
    return keep


def _walk(roots, counters, stat):
    links = {}  # only files with st_nlink > 1, keyed by (st_dev, st_ino)
    stack = list(reversed(_outermost(roots)))
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            counters["unreadable"] += 1
            continue
        subdirs = []
        for e in entries:
            try:
                if e.is_symlink():
                    continue
                if e.is_dir(follow_symlinks=False):
                    subdirs.append(e.path)
                elif e.is_file(follow_symlinks=False):
                    st = stat(e.path)
                    disk = st.st_blocks * 512
                    if st.st_nlink > 1:
                        key = (st.st_dev, st.st_ino)
                        if key in links:
                            disk = 0
                        else:
                            links[key] = True
                    yield e.path, st.st_size, int(st.st_mtime), disk
            except OSError:
                continue
        stack.extend(reversed(subdirs))


def scan(conn, roots, *, device, clock=time.time, progress=None, stat=os.lstat):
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
        space = []
        last = roots[0] if roots else ""

        def flush():
            conn.executemany("INSERT OR REPLACE INTO files VALUES (?, ?, ?, ?)", batch)
            conn.executemany("INSERT OR REPLACE INTO file_space (scan_id, path, disk_bytes) VALUES (?, ?, ?)", space)
            batch.clear()
            space.clear()
            if progress:
                progress(n, total, last)

        for path, size, mtime, disk in _walk(roots, counters, stat):
            batch.append((scan_id, path, size, mtime))
            space.append((scan_id, path, disk))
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
        for table in ("files", "disks", "file_space"):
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
