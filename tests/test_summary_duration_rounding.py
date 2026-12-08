import contextlib
import datetime
import io
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from o_drive import cli, index


STARTED = 1_765_432_100


def _summary_text(durations, device="rounding-host", started=STARTED):
    """Record one scan per duration (the last one is the latest) and run `o_drive summary`."""
    with tempfile.TemporaryDirectory() as temporary:
        base = Path(temporary)
        home = base / "home"
        home.mkdir()
        data = base / "data"
        connection = index.open_index(data / "o_drive" / "index.db")
        try:
            for offset, duration in enumerate(durations):
                connection.execute(
                    "INSERT INTO scans (device, roots, started_at, duration_seconds, files, bytes, unreadable_dirs)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (device, "[]", started + offset, duration, 3, 0, 1),
                )
            connection.commit()
        finally:
            connection.close()
        output = io.StringIO()
        with patch.dict(os.environ, {"HOME": str(home), "XDG_DATA_HOME": str(data)}, clear=False), patch(
            "o_drive.cli.socket.gethostname", return_value=device
        ), contextlib.redirect_stdout(output):
            code = cli.main(["summary"])
        return code, output.getvalue()


def _scan_line(test, text, started):
    when = datetime.datetime.fromtimestamp(started).strftime("%Y-%m-%d %H:%M")
    lines = [line for line in text.splitlines() if when in line]
    test.assertEqual(len(lines), 1, text)
    return lines[0]


def _shown(value):
    return re.compile(r"(?<![\d.])" + re.escape(value) + r" s(?![A-Za-z])")


class SummaryDurationRoundingTests(unittest.TestCase):
    def assert_duration(self, duration, expected):
        code, text = _summary_text([duration])
        self.assertEqual(code, 0, text)
        line = _scan_line(self, text, STARTED)
        self.assertRegex(line, _shown(expected))
        self.assertNotIn("seconds", text)
        return line, text

    def test_rounds_to_one_decimal_with_space_and_s(self):
        cases = {
            5.46: "5.5",
            0.04: "0.0",
            123.456: "123.5",
            0.96: "1.0",
            7.0: "7.0",
            2.849: "2.8",
            3725.678: "3725.7",
            0.0: "0.0",
        }
        for duration, expected in cases.items():
            with self.subTest(duration=duration):
                self.assertEqual("%.1f" % duration, expected)
                line, text = self.assert_duration(duration, expected)
                raw = repr(duration)
                if raw != expected:
                    self.assertNotIn(raw, text)

    def test_half_way_value_follows_percent_format_rounding(self):
        line, text = self.assert_duration(4.25, "%.1f" % 4.25)
        self.assertTrue(re.search(r"(?<![\d.])4\.[23] s(?![A-Za-z])", line), line)
        self.assertNotIn("4.25", text)

    def test_long_fraction_is_not_printed(self):
        line, text = self.assert_duration(19.987654, "20.0")
        self.assertNotIn("19.98", text)
        self.assertNotIn("19.9", line)

    def test_only_latest_scan_duration_is_shown_rounded(self):
        code, text = _summary_text([88.88, 6.04])
        self.assertEqual(code, 0, text)
        line = _scan_line(self, text, STARTED + 1)
        self.assertRegex(line, _shown("6.0"))
        self.assertNotIn("6.04", text)
        self.assertNotIn("88.9", text)
        self.assertNotIn("seconds", text)

    def test_rest_of_scan_line_and_summary_unchanged(self):
        code, text = _summary_text([11.11])
        self.assertEqual(code, 0, text)
        when = datetime.datetime.fromtimestamp(STARTED).strftime("%Y-%m-%d %H:%M")
        line = _scan_line(self, text, STARTED)
        self.assertTrue(line.startswith("Scan: " + when), line)
        self.assertRegex(line, _shown("11.1"))
        self.assertIn("Files: 3", text)
        self.assertIn("Unreadable folders: 1", text)
        self.assertIn("Disks:", text)
        self.assertIn("Biggest folders:", text)
        self.assertIn("Flagged space by reason:", text)
        self.assertIn("Total flagged:", text)


if __name__ == "__main__":
    unittest.main()
