import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from o_drive import cli, flags, index
from o_drive.scan import scan
from o_drive.sizes import format_size

REASONS = ("cache", "download", "venv", "build", "node_modules", "trash")
KEYWORDS = {
    "cache": "rebuilt",
    "download": "30 days",
    "venv": "requirements",
    "build": "next build",
    "node_modules": "npm install",
    "trash": "already deleted",
}


def _whys(items):
    return {group["reason"]: group for group in flags.by_reason(items)}


class WhyLineTests(unittest.TestCase):
    def test_every_reason_has_a_single_non_empty_line(self):
        items = [
            {"path": "/x/%s" % reason, "reason": reason, "bytes": 3 + number}
            for number, reason in enumerate(REASONS)
        ]
        groups = _whys(items)
        self.assertEqual(set(groups), set(REASONS))
        for reason in REASONS:
            why = groups[reason]["why"]
            self.assertIsInstance(why, str)
            self.assertTrue(why.strip(), reason)
            self.assertNotIn("\n", why, reason)

    def test_each_line_mentions_what_makes_its_reason_safe(self):
        items = [
            {"path": "/q/%d" % number, "reason": reason, "bytes": 1000 - number}
            for number, reason in enumerate(REASONS)
        ]
        groups = _whys(items)
        for reason, keyword in KEYWORDS.items():
            self.assertIn(keyword, groups[reason]["why"].lower(), reason)

    def test_lines_are_distinct_per_reason(self):
        items = [{"path": "/d/" + reason, "reason": reason, "bytes": 9} for reason in REASONS]
        whys = [group["why"] for group in flags.by_reason(items)]
        self.assertEqual(len(set(whys)), len(REASONS))

    def test_line_depends_only_on_reason_not_on_the_items(self):
        first = _whys([
            {"path": "/a/node_modules", "reason": "node_modules", "bytes": 1},
        ])["node_modules"]["why"]
        second = _whys([
            {"path": "/z/one/node_modules", "reason": "node_modules", "bytes": 900},
            {"path": "/z/two/node_modules", "reason": "node_modules", "bytes": 0},
            {"path": "/z/Trash", "reason": "trash", "bytes": 5000},
        ])["node_modules"]["why"]
        self.assertEqual(first, second)

    def test_single_reason_group_keeps_existing_keys_next_to_why(self):
        groups = flags.by_reason([
            {"path": "/home/u/Downloads/b.iso", "reason": "download", "bytes": 12},
            {"path": "/home/u/Downloads/a.deb", "reason": "download", "bytes": 30},
        ])
        self.assertEqual(len(groups), 1)
        group = groups[0]
        self.assertEqual(
            set(group), {"reason", "label", "bytes", "count", "biggest", "why"}
        )
        self.assertEqual(group["reason"], "download")
        self.assertEqual((group["bytes"], group["count"]), (42, 2))
        self.assertEqual(
            group["biggest"],
            [{"path": "/home/u/Downloads/a.deb", "bytes": 30},
             {"path": "/home/u/Downloads/b.iso", "bytes": 12}],
        )
        self.assertIn("30 days", group["why"].lower())
        self.assertEqual(groups, flags.by_reason([
            {"path": "/home/u/Downloads/a.deb", "reason": "download", "bytes": 30},
            {"path": "/home/u/Downloads/b.iso", "reason": "download", "bytes": 12},
        ]))

    def test_empty_items_give_no_groups(self):
        self.assertEqual(flags.by_reason([]), [])


class SummaryWhyTests(unittest.TestCase):
    def test_summary_prints_why_after_label_and_before_biggest_paths(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            home = base / "home"
            home.mkdir()
            started = 1_650_000_000

            def make(relative, size, mtime=None):
                path = home / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"z" * size)
                if mtime is not None:
                    os.utime(path, (mtime, mtime))

            old = started - 45 * 86400
            make(".cache/thumbs/a.png", 2100)
            make("code/tool/__pycache__/m.pyc", 1300)
            make(".local/share/Trash/files/gone.txt", 3300)
            make("envs/py/pyvenv.cfg", 40)
            make("envs/py/lib/site.py", 4400)
            make("web/node_modules/left/index.js", 5500)
            make("web/package.json", 20)
            make("web/dist/bundle.js", 6600)
            make("Downloads/setup.deb", 7700, old)
            make("Downloads/disk.iso", 800, old)
            make("Downloads/keep.txt", 900, old)

            data = base / "data"
            device = "why-host"
            connection = index.open_index(data / "o_drive" / "index.db")
            try:
                scan(connection, [home], device=device, clock=iter((started, started + 1.5)).__next__)
                items = flags.flagged(connection, device, home=str(home))
            finally:
                connection.close()
            groups = flags.by_reason(items)
            self.assertEqual({group["reason"] for group in groups}, set(REASONS))

            output = io.StringIO()
            with patch.dict(os.environ, {"HOME": str(home), "XDG_DATA_HOME": str(data)}, clear=False), patch(
                "o_drive.cli.socket.gethostname", return_value=device
            ), contextlib.redirect_stdout(output):
                self.assertEqual(cli.main(["summary"]), 0)
            lines = output.getvalue().splitlines()

            start = lines.index("Flagged space by reason:")
            end = next(i for i, line in enumerate(lines) if line.startswith("Total flagged:"))
            section = lines[start + 1:end]
            expected_length = sum(2 + len(group["biggest"]) for group in groups)
            self.assertEqual(len(section), expected_length)

            position = 0
            for group in groups:
                self.assertEqual(
                    section[position],
                    "  %s: %s" % (group["label"], format_size(group["bytes"])),
                )
                self.assertIn(group["why"], section[position + 1])
                self.assertIn(KEYWORDS[group["reason"]], section[position + 1].lower())
                for offset, item in enumerate(group["biggest"]):
                    self.assertEqual(
                        section[position + 2 + offset],
                        "    %s  %s" % (format_size(item["bytes"]), item["path"]),
                    )
                position += 2 + len(group["biggest"])

            self.assertEqual(
                lines[end], "Total flagged: %s" % format_size(sum(item["bytes"] for item in items))
            )


if __name__ == "__main__":
    unittest.main()
