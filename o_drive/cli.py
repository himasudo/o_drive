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
    sub.add_parser("summary", help="show the latest scan and what could be freed")
    sv = sub.add_parser("serve", help="show the page in your browser")
    sv.add_argument("--port", type=int, default=8765, help="port to listen on (default 8765)")
    return top


def _serve(port):
    from . import index, server as server_mod

    try:
        srv = server_mod.make_server(
            index.default_index_path(), home=os.path.expanduser("~"),
            scan_paths=[os.path.expanduser("~")], device=socket.gethostname(), port=port)
    except OSError as e:
        print("Error: cannot listen on port %d (%s). Try another port with --port, for example --port %d."
              % (port, e, port + 1))
        return 1
    try:
        print("Open http://127.0.0.1:%d/?token=%s" % (srv.server_address[1], srv.token), flush=True)
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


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


def _summary():
    import time

    from . import flags, index
    from .sizes import format_size

    path = index.default_index_path()
    if not path.is_file():
        print("No scan yet. Run `o_drive scan` first.")
        return 1
    conn = index.open_index(path)
    try:
        device = socket.gethostname()
        scan = index.latest_scan(conn, device)
        if not scan:
            print("No scan yet for this device. Run `o_drive scan` first.")
            return 1
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(scan["started_at"]))
        print("Scan: %s (duration %.1f s)" % (when, scan["duration_seconds"]))
        print("Files: %d" % scan["files"])
        print("Unreadable folders: %d" % scan["unreadable_dirs"])
        print("Disks:")
        for disk in index.disks(conn, device):
            print("  %s: size %s, used %s, free %s" % (
                disk["mount"], format_size(disk["size"]), format_size(disk["used"]), format_size(disk["free"])))
        print("Biggest folders:")
        for folder, size in index.folders(conn, device, limit=20):
            print("  %s  %s" % (format_size(size), folder))
        items = flags.flagged(conn, device, home=os.path.expanduser("~"))
        groups = flags.by_reason(items)
        print("Flagged space by reason:")
        for group in groups:
            print("  %s: %s" % (group["label"], format_size(group["bytes"])))
            print("    %s" % group["why"])
            for item in group["biggest"]:
                print("    %s  %s" % (format_size(item["bytes"]), item["path"]))
        print("Total flagged: %s" % format_size(sum(item["bytes"] for item in items)))
        return 0
    finally:
        conn.close()


def main(argv=None):
    top = parser()
    args = top.parse_args(argv)
    if args.command == "scan":
        return _scan(args.paths)
    if args.command == "serve":
        return _serve(args.port)
    if args.command == "summary":
        return _summary()
    top.print_help()
    return 0
