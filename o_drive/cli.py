"""The o_drive command."""

import argparse
import os
import socket

from . import __version__


def parser():
    top = argparse.ArgumentParser(prog="o_drive", description="See and free up space across your devices and accounts.")
    top.add_argument("--version", action="version", version="o_drive " + __version__)
    sub = top.add_subparsers(dest="command")
    sc = sub.add_parser("scan", help="scan folders into the index")
    sc.add_argument("paths", nargs="*", help="folders to scan (default: home folder)")
    return top


def _scan(paths):
    from . import index, scan as scan_mod
    from .sizes import format_size

    paths = paths or [os.path.expanduser("~")]
    for p in paths:
        if not os.path.exists(p):
            print("Error: folder not found: %s. Check the path and try again." % p)
            return 1
    conn = index.open_index(index.default_index_path())
    try:
        rec = scan_mod.scan(conn, paths, device=socket.gethostname())
    except FileNotFoundError as e:
        print("Error: %s" % e)
        return 1
    finally:
        conn.close()
    print("Files counted: %d" % rec["files"])
    print("Total size: %s" % format_size(rec["bytes"]))
    print("Unreadable folders: %d" % rec["unreadable_dirs"])
    print("Duration: %.1f seconds" % rec["duration_seconds"])
    return 0


def main(argv=None):
    top = parser()
    args = top.parse_args(argv)
    if args.command == "scan":
        return _scan(args.paths)
    top.print_help()
    return 0
