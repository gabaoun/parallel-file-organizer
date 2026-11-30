import shutil
import tempfile
import unittest
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from app.cli import main


class TestCli(unittest.TestCase):

    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.path = Path(self.test_dir)

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def _run(self, *argv):
        with patch("app.cli.load_config", return_value={"extensions": {"Images": ["jpg"]}, "others_folder": "Others"}):
            main(list(argv))

    def test_non_directory_path_is_a_parser_error(self):
        missing = self.path / "does_not_exist"
        err = StringIO()
        with redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
            self._run("--path", str(missing))
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("not an existing directory", err.getvalue())

    def test_file_path_is_a_parser_error(self):
        f = self.path / "file.txt"
        f.write_text("x")
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            self._run("--path", str(f))

    def test_dry_run_changes_nothing(self):
        (self.path / "a.jpg").write_text("x")
        self._run("--path", str(self.path), "--dry-run")
        self.assertTrue((self.path / "a.jpg").exists())
        self.assertFalse((self.path / "Images").exists())
        self.assertFalse((self.path / "undo_log.json").exists())

    def test_path_mode_organizes(self):
        (self.path / "a.jpg").write_text("x")
        self._run("--path", str(self.path))
        self.assertTrue((self.path / "Images" / "a.jpg").exists())


if __name__ == '__main__':
    unittest.main()
