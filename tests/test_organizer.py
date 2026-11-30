import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

# Import from package
from app.core import Organizer


class TestOrganizer(unittest.TestCase):

    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.path = Path(self.test_dir)
        # Mock Config
        self.config = {
            "extensions": {
                "Images": [".jpg", ".png"]
            },
            "others_folder": "Others"
        }
        self.organizer = Organizer(self.config, dry_run=False)

    def tearDown(self):
        try:
            shutil.rmtree(self.test_dir)
        except PermissionError:
            pass # Windows sometimes holds the file

    def test_find_folder(self):
        """Tests folder lookup logic."""
        self.assertEqual(self.organizer._find_folder('.jpg'), 'Images')
        self.assertEqual(self.organizer._find_folder('.exe'), 'Others')

    def test_dry_run_does_not_move(self):
        """Tests if Dry Run respects files."""
        self.organizer.dry_run = True
        
        dummy = self.path / "test.jpg"
        dummy.touch()
        
        self.organizer.organize_by_extension(self.path)
        
        # File should remain in place
        self.assertTrue(dummy.exists())
        # Images folder should NOT exist
        self.assertFalse((self.path / "Images").exists())

    def test_real_move(self):
        """Tests real file move."""
        dummy = self.path / "photo.jpg"
        dummy.touch()
        
        self.organizer.organize_by_extension(self.path)
        
        expected = self.path / "Images" / "photo.jpg"
        self.assertTrue(expected.exists())
        self.assertFalse(dummy.exists())

    def test_ignore_hidden_files(self):
        """Tests if hidden files are ignored."""
        hidden = self.path / ".gitkeep"
        hidden.touch()
        
        self.organizer.organize_by_extension(self.path)
        
        # File should remain where it is
        self.assertTrue(hidden.exists())
        self.assertFalse((self.path / "Others" / ".gitkeep").exists())

    def test_recursive_move(self):
        """Tests if it finds files in subfolders."""
        subfolder = self.path / "Old_Downloads"
        subfolder.mkdir()
        
        nested_file = subfolder / "old_photo.jpg"
        nested_file.touch()
        
        # Activate recursion
        self.organizer.organize_by_extension(self.path, recursive=True)
        
        expected = self.path / "Images" / "old_photo.jpg"
        
        self.assertTrue(expected.exists())
        self.assertFalse(nested_file.exists())

    def test_remove_empty_folders(self):
        """Tests if empty folders are removed after moving."""
        subfolder = self.path / "To_Delete"
        subfolder.mkdir()
        
        file_inside = subfolder / "img.jpg"
        file_inside.touch()
        
        # Move AND clean
        self.organizer.organize_by_extension(self.path, recursive=True, remove_empty=True)
        
        # File moved
        self.assertTrue((self.path / "Images" / "img.jpg").exists())
        # Original folder deleted
        self.assertFalse(subfolder.exists())

    def test_concurrent_same_name_collision_loses_nothing(self):
        """Two (or more) source folders with the same file name must not overwrite each other."""
        import time

        count = 12
        for i in range(count):
            folder = self.path / f"src_{i}"
            folder.mkdir()
            (folder / "x.jpg").write_text(f"content-{i}")

        original = Organizer._replace_file

        def slow_replace(src, dst):
            time.sleep(0.02)  # widen the window between choosing a name and moving
            original(src, dst)

        with patch.object(Organizer, "_replace_file", staticmethod(slow_replace)):
            self.organizer.organize_by_extension(self.path, recursive=True)

        moved = list((self.path / "Images").iterdir())
        self.assertEqual(len(moved), count)
        contents = {f.read_text() for f in moved}
        self.assertEqual(contents, {f"content-{i}" for i in range(count)})
        self.assertEqual(self.organizer.stats["errors"], 0)

    def test_recursive_skips_hidden_dirs_and_output_folders(self):
        """Recursive mode must not touch .git, node_modules or already organized folders."""
        git_file = self.path / ".git" / "objects" / "pic.jpg"
        git_file.parent.mkdir(parents=True)
        git_file.touch()
        node_file = self.path / "node_modules" / "pkg" / "logo.png"
        node_file.parent.mkdir(parents=True)
        node_file.touch()
        done = self.path / "Images" / "already.jpg"
        done.parent.mkdir()
        done.touch()
        main_py = self.path / "main.py"
        main_py.touch()

        self.organizer.organize_by_extension(self.path, recursive=True)

        self.assertTrue(git_file.exists())
        self.assertTrue(node_file.exists())
        self.assertTrue(done.exists())
        self.assertFalse(list((self.path / "Images").glob("already_*")))
        # main.py is no longer special-cased: it is organized like any other file
        self.assertFalse(main_py.exists())
        self.assertTrue((self.path / "Others" / "main.py").exists())

    def test_remove_empty_only_touches_parents_of_moved_files(self):
        """Pre-existing empty folders must survive remove_empty."""
        untouched = self.path / "keep_me_empty"
        untouched.mkdir()
        emptied = self.path / "a" / "b"
        emptied.mkdir(parents=True)
        (emptied / "img.jpg").touch()

        self.organizer.organize_by_extension(self.path, recursive=True, remove_empty=True)

        self.assertTrue(untouched.exists())
        self.assertFalse(emptied.exists())
        self.assertFalse((self.path / "a").exists())
        self.assertTrue(self.path.exists())

    def test_remove_empty_keeps_parent_with_other_content(self):
        parent = self.path / "mixed"
        parent.mkdir()
        (parent / "img.jpg").touch()
        (parent / ".hidden").touch()

        self.organizer.organize_by_extension(self.path, recursive=True, remove_empty=True)

        self.assertTrue(parent.exists())

    def test_errors_are_collected_with_file_names(self):
        (self.path / "broken.jpg").touch()
        with patch.object(Organizer, "_replace_file", side_effect=OSError("disk on fire")):
            self.organizer.organize_by_extension(self.path)

        self.assertEqual(self.organizer.stats["errors"], 1)
        self.assertEqual(len(self.organizer.error_messages), 1)
        self.assertIn("broken.jpg", self.organizer.error_messages[0])
        self.assertIn("disk on fire", self.organizer.error_messages[0])
        # failed move must not leave a placeholder behind, and the source stays put
        self.assertTrue((self.path / "broken.jpg").exists())
        self.assertFalse((self.path / "Images" / "broken.jpg").exists())

    @patch('app.core.check_esc_pressed', return_value=True)
    @patch('app.core.flush_input')
    @patch('app.core.logger')
    def test_abort_immediate(self, mock_logger, mock_flush, mock_check_esc):
        """Tests if ESC press aborts the operation."""
        # Create mocks to simulate files
        dummy_files = []
        for i in range(10):
            p = MagicMock(spec=Path)
            p.name = f'file_{i}.txt'
            p.suffix = '.txt'
            p.is_file.return_value = True
            p.stat.return_value.st_ctime = 1000000 
            dummy_files.append(p)
        
        # Mock _get_files and _move_single_file (avoid real IO) together
        with (
            patch.object(self.organizer, '_get_files', return_value=dummy_files),
            patch.object(self.organizer, '_move_single_file', return_value="Success"),
        ):
            self.organizer.organize_by_extension(Path('.'))

            # Check if abort message was logged
            mock_logger.warning.assert_called_with("Operation aborted by user (ESC pressed).")

if __name__ == '__main__':
    unittest.main()