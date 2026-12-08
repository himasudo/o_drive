import os
import stat
import tempfile
import unittest
from pathlib import Path

from o_drive.index import default_index_path, devices, latest_scan, open_index
from o_drive.sizes import format_size


class SizesAndIndexTests(unittest.TestCase):
    def test_format_size_uses_decimal_units_at_each_boundary(self):
        self.assertEqual(format_size(0), "0 B")
        self.assertEqual(format_size(73), "73 B")
        self.assertEqual(format_size(999), "999 B")
        self.assertEqual(format_size(1_000), "1.0 kB")
        self.assertEqual(format_size(1_234_567), "1.2 MB")
        self.assertEqual(format_size(1_000_000_000), "1.0 GB")
        self.assertEqual(format_size(1_500_000_000), "1.5 GB")
        self.assertEqual(format_size(1_000_000_000_000_000), "1.0 PB")

    def test_default_index_path_honours_xdg_and_empty_xdg_falls_back_to_home(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            self.assertEqual(
                default_index_path({"HOME": str(base / "home"), "XDG_DATA_HOME": str(base / "data")}),
                base / "data" / "o_drive" / "index.db",
            )
            self.assertEqual(
                default_index_path({"HOME": str(base / "home"), "XDG_DATA_HOME": ""}),
                base / "home" / ".local" / "share" / "o_drive" / "index.db",
            )

    def test_open_index_creates_private_database_and_preserves_existing_data(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "new" / "nested" / "index.db"
            old_umask = os.umask(0)
            try:
                connection = open_index(path)
            finally:
                os.umask(old_umask)
            self.assertTrue(path.is_file())
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(devices(connection), [])
            self.assertIsNone(latest_scan(connection, "absent-device"))
            connection.execute("CREATE TABLE preserved_value (value TEXT)")
            connection.execute("INSERT INTO preserved_value VALUES ('kept')")
            connection.commit()
            connection.close()

            reopened = open_index(path)
            self.assertEqual(reopened.execute("SELECT value FROM preserved_value").fetchone()[0], "kept")
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            reopened.close()


if __name__ == "__main__":
    unittest.main()
