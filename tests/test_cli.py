import contextlib
import io
import unittest

from o_drive import __version__, cli


class Version(unittest.TestCase):
    def test_version_names_the_program_and_its_version(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as stop:
            cli.main(["--version"])
        self.assertEqual(stop.exception.code, 0)
        self.assertEqual(out.getvalue().strip(), "o_drive " + __version__)

    def test_no_command_prints_the_help(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main([]), 0)
        self.assertIn("usage: o_drive", out.getvalue())


if __name__ == "__main__":
    unittest.main()
