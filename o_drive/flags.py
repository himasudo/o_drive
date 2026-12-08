"""Find likely reclaimable space using the indexed scan data."""

import json
import os

from . import index

DAY = 86400
DOWNLOAD_EXTS = (".deb", ".appimage", ".iso", ".zip", ".tar.gz", ".tgz", ".exe", ".dmg")
BUILD_NAMES = ("build", "dist", "target")
BUILD_MARKERS = ("pyproject.toml", "package.json", "Cargo.toml", "Makefile")
LABELS = {
    "cache": "Caches",
    "node_modules": "node_modules folders",
    "venv": "Virtual environments",
    "build": "Build output",
    "trash": "Trash",
    "download": "Old downloads",
}

WHY = {
    "cache": "Safe to remove: caches are rebuilt by the programs that use them, so the cost is slower first runs afterwards.",
    "download": "These are installers and archives not changed for 30 days; check you do not need them, because removing them means downloading them again.",
    "venv": "Safe to remove: virtual environments are recreated from the project's requirements, at the cost of reinstalling packages.",
    "build": "Safe to remove: the next build makes it again, at the cost of rebuild time.",
    "node_modules": "Safe to remove: it comes back with npm install, at the cost of a download and install.",
    "trash": "Safe to remove: the trash holds files already deleted, but emptying it makes them unrecoverable.",
}


def _folder_total(conn, scan_id, folder):
    prefix = folder.rstrip("/") + "/"
    return conn.execute(
        "SELECT COALESCE(SUM(size), 0), COUNT(*) FROM files "
        "WHERE scan_id = ? AND path >= ? AND path < ?",
        (scan_id, prefix, prefix[:-1] + "0"),
    ).fetchone()


def _component_folders(conn, scan_id, component):
    # instr avoids LIKE treating underscores in names as wildcards.
    cur = conn.execute(
        "SELECT DISTINCT substr(path, 1, instr(path, ?) + length(?) - 2) "
        "FROM files WHERE scan_id = ? AND instr('/' || path || '/', ?) > 0",
        ("/" + component + "/", "/" + component + "/", scan_id, "/" + component + "/"),
    )
    return [row[0] for row in cur]


def flagged(conn, device, *, home) -> list[dict]:
    row = index._scan_row(conn, device)
    if not row:
        return []
    scan_id, started = row[0], row[3]
    roots = [os.path.abspath(root) for root in json.loads(row[2])]
    home = os.path.abspath(home).rstrip("/") or "/"
    candidates = {}
    special_folders = {
        os.path.normpath(os.path.join(home, ".cache")),
        os.path.normpath(os.path.join(home, ".local", "share", "Trash")),
    }

    def has_hidden_ancestor(path):
        path = os.path.normpath(path)
        def contains(root, child):
            return child == root or child.startswith(root.rstrip("/") + "/")

        if contains(home, path):
            root = home
        else:
            containing = [r for r in roots if contains(r, path)]
            if not containing:
                return False
            root = max(containing, key=len)
        relative_parent = os.path.relpath(os.path.dirname(path), root)
        return relative_parent != "." and any(
            part.startswith(".") for part in relative_parent.split(os.sep)
        )

    def add(path, reason):
        path = os.path.normpath(path)
        if path not in special_folders and has_hidden_ancestor(path):
            return
        candidates[path] = reason

    add(os.path.join(home, ".cache"), "cache")
    add(os.path.join(home, ".local", "share", "Trash"), "trash")
    for path in _component_folders(conn, scan_id, "__pycache__"):
        add(path, "cache")
    for path in _component_folders(conn, scan_id, "node_modules"):
        add(path, "node_modules")

    for (path,) in conn.execute(
        "SELECT path FROM files WHERE scan_id = ? AND "
        "substr(path, -length('/pyvenv.cfg')) = '/pyvenv.cfg'", (scan_id,)
    ):
        add(os.path.dirname(path), "venv")

    parents = set()
    for marker in BUILD_MARKERS:
        for (path,) in conn.execute(
            "SELECT path FROM files WHERE scan_id = ? AND "
            "substr(path, -length(?)) = ?", (scan_id, "/" + marker, "/" + marker)
        ):
            parents.add(os.path.dirname(path))
    for parent in parents:
        for name in BUILD_NAMES:
            add(os.path.join(parent, name), "build")

    folder_items = []
    for path, reason in candidates.items():
        total, count = _folder_total(conn, scan_id, path)
        if count:
            folder_items.append({"path": path, "reason": reason, "bytes": total})
    folder_items.sort(key=lambda item: (item["path"].count(os.sep), item["path"]))
    outer = []
    for item in folder_items:
        if not any(item["path"].startswith(parent["path"].rstrip("/") + "/") for parent in outer):
            outer.append(item)

    downloads = os.path.join(home, "Downloads").rstrip("/") + "/"
    upper = downloads[:-1] + "0"
    cutoff = started - 30 * DAY
    for path, size in conn.execute(
        "SELECT path, size FROM files WHERE scan_id = ? AND path >= ? AND path < ? AND mtime < ?",
        (scan_id, downloads, upper, cutoff),
    ):
        if path.lower().endswith(DOWNLOAD_EXTS) and not any(
            path.startswith(folder["path"].rstrip("/") + "/") for folder in outer
        ):
            outer.append({"path": path, "reason": "download", "bytes": size})
    return sorted(outer, key=lambda item: item["path"])


def by_reason(items) -> list[dict]:
    groups = {}
    for item in items:
        groups.setdefault(item["reason"], []).append(item)
    result = []
    for reason, group in groups.items():
        group.sort(key=lambda item: (-item["bytes"], item["path"]))
        result.append({
            "reason": reason,
            "label": LABELS.get(reason, reason),
            "why": WHY.get(reason, ""),
            "bytes": sum(item["bytes"] for item in group),
            "count": len(group),
            "biggest": [{"path": item["path"], "bytes": item["bytes"]} for item in group[:5]],
        })
    return sorted(result, key=lambda group: (-group["bytes"], group["reason"]))
