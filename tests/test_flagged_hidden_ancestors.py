import os
import shutil
import tempfile
import unittest
from pathlib import Path

from o_drive import flags, index
from o_drive.scan import scan


class FlaggedHiddenAncestorTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.home = self.base / "home"
        self.home.mkdir()
        self.external_root = self.base / ".attached-volume"
        self.external_root.mkdir()
        self.connection = index.open_index(self.base / "data" / "index.db")

    def tearDown(self):
        self.connection.close()
        self.temporary.cleanup()

    def _file(self, root, relative, *, mtime=None):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def test_hidden_ancestors_are_ignored_but_hidden_target_and_special_folders_remain(self):
        started = 1_950_000_000
        cutoff = started - 30 * 86400
        hidden = [
            ".local/lib/node_modules/pkg/index.js",
            ".nvm/versions/node/v20.0.0/lib/node_modules/npm/index.js",
            ".vscode/extensions/ms-python.vscode-pylance/package.json",
            ".vscode/extensions/ms-python.vscode-pylance/dist/server.js",
            ".vscode/extensions/some.ext/node_modules/m/index.js",
            ".config/discord/0.0.1/modules/node_modules/x/index.js",
            ".local/share/uv/python/cpython-3.12/lib/python3.12/__pycache__/os.cpython-312.pyc",
        ]
        for relative in hidden:
            self._file(self.home, relative)

        self._file(self.home, "proj/node_modules/package.js")
        self._file(self.home, "proj/.venv/pyvenv.cfg")
        self._file(self.home, "app/pyproject.toml")
        self._file(self.home, "app/dist/bundle")
        self._file(self.home, "src/__pycache__/module.pyc")
        self._file(self.home, ".cache/cache-entry")
        self._file(self.home, ".local/share/Trash/trashed-item")
        old_download = self._file(self.home, "Downloads/aged-image.dmg", mtime=cutoff - 1)
        self._file(self.home, "Downloads/current-package.deb", mtime=cutoff)

        self._file(self.external_root, "project/node_modules/module.js")
        self._file(self.external_root, "project/.venv/pyvenv.cfg")
        self._file(self.external_root, "project/Makefile")
        self._file(self.external_root, "project/build/output")
        self._file(self.external_root, "project/__pycache__/module.pyc")
        self._file(self.external_root, "project/.state/node_modules/not-flagged.js")

        scan(
            self.connection,
            [self.home, self.external_root],
            device="hidden-ancestor-device",
            clock=iter((started, started + 1)).__next__,
        )
        shutil.rmtree(self.home)
        shutil.rmtree(self.external_root)

        items = flags.flagged(self.connection, "hidden-ancestor-device", home=self.home)

        self.assertEqual(
            {item["path"]: item["reason"] for item in items},
            {
                str(self.home / ".cache"): "cache",
                str(self.home / ".local/share/Trash"): "trash",
                str(old_download): "download",
                str(self.home / "app/dist"): "build",
                str(self.home / "proj/.venv"): "venv",
                str(self.home / "proj/node_modules"): "node_modules",
                str(self.home / "src/__pycache__"): "cache",
                str(self.external_root / "project/.venv"): "venv",
                str(self.external_root / "project/__pycache__"): "cache",
                str(self.external_root / "project/build"): "build",
                str(self.external_root / "project/node_modules"): "node_modules",
            },
        )


if __name__ == "__main__":
    unittest.main()
