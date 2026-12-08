"""Size and free space of the filesystems a set of folders lives on."""

import os


def _mount_point(path):
    path = os.path.abspath(path)
    dev = os.stat(path).st_dev
    while True:
        parent = os.path.dirname(path)
        if parent == path or os.stat(parent).st_dev != dev:
            return path
        path = parent


def filesystems(paths):
    seen = {}
    for p in paths:
        dev = os.stat(p).st_dev
        if dev in seen:
            continue
        mount = _mount_point(p)
        v = os.statvfs(p)
        seen[dev] = {
            "mount": mount,
            "size": v.f_blocks * v.f_frsize,
            "used": (v.f_blocks - v.f_bfree) * v.f_frsize,
            "free": v.f_bavail * v.f_frsize,
        }
    return list(seen.values())
