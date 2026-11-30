import json
import shutil
import tempfile
import threading
import unittest
import warnings
from pathlib import Path

from app.core import Organizer, UndoManager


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

    def test_undo_reverts_only_the_last_run(self):
        root = Path(self.test_dir)
        organizer = Organizer({"extensions": {"Images": ["jpg"]}, "others_folder": "Others"})

        (root / "first.jpg").write_text("1")
        organizer.organize_by_extension(root)
        (root / "second.jpg").write_text("2")
        organizer.organize_by_extension(root)

        results = organizer.undo_operation(root)

        self.assertEqual(len(results), 1)
        self.assertTrue((root / "second.jpg").exists())
        self.assertTrue((root / "Images" / "first.jpg").exists())
        self.assertFalse((root / "undo_log.json").exists())

    def test_dry_run_keeps_previous_journal(self):
        root = Path(self.test_dir)
        organizer = Organizer({"extensions": {"Images": ["jpg"]}, "others_folder": "Others"})
        (root / "a.jpg").write_text("a")
        organizer.organize_by_extension(root)

        (root / "b.jpg").write_text("b")
        organizer.dry_run = True
        organizer.organize_by_extension(root)
        organizer.dry_run = False

        self.assertEqual(len(organizer.undo_operation(root)), 1)
        self.assertTrue((root / "a.jpg").exists())

    def test_undo_with_corrupt_journal_reports_error(self):
        root = Path(self.test_dir)
        (root / "undo_log.json").write_text("garbage", encoding="utf-8")
        organizer = Organizer({"extensions": {}, "others_folder": "Others"})
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            results = organizer.undo_operation(root)
        self.assertEqual(len(results), 1)
        self.assertIn("unreadable", results[0])


if __name__ == '__main__':
    unittest.main()
