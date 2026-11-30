import json
import shutil
import tempfile
import threading
import unittest
import warnings
from pathlib import Path

from app.core import UndoManager


class TestUndoManager(unittest.TestCase):

    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.log = Path(self.test_dir) / "undo_log.json"

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_concurrent_register_keeps_every_entry(self):
        mgr = UndoManager(self.log)
        threads = [
            threading.Thread(target=lambda i=i: mgr.register_move(f"s{i}", f"d{i}"))
            for i in range(50)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        on_disk = json.loads(self.log.read_text(encoding="utf-8"))
        self.assertEqual(len(on_disk), 50)
        self.assertEqual({e["src"] for e in on_disk}, {f"s{i}" for i in range(50)})
        self.assertFalse(self.log.with_name("undo_log.json.tmp").exists())

    def test_corrupt_log_is_preserved_and_warned(self):
        self.log.write_text("{not json", encoding="utf-8")
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            mgr = UndoManager(self.log)

        self.assertEqual(mgr.history, [])
        self.assertIsNotNone(mgr.load_error)
        self.assertTrue(any("unreadable" in str(w.message) for w in caught))
        backup = self.log.with_name("undo_log.json.corrupt")
        self.assertEqual(backup.read_text(encoding="utf-8"), "{not json")


if __name__ == '__main__':
    unittest.main()
