import contextlib
import json
import os
import re
import shutil
import time
import warnings
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock

from .utils import check_esc_pressed, console, flush_input, setup_logger

logger = setup_logger()

# Try to import watchdog, but don't fail if not available
try:
    from watchdog.events import FileSystemEventHandler
    from watchdog.observers import Observer
    HAS_WATCHDOG = True
except ImportError:
    HAS_WATCHDOG = False

class UndoManager:
    """Best-effort journal of file moves, used to undo the last run.

    Thread-safe: appends and saves are serialized by a lock, and the journal is written
    to a temporary file and swapped in with os.replace, so a crash mid-write cannot leave
    a truncated log behind.
    """
    def __init__(self, history_file: Path, new_session: bool = False):
        """With new_session=True the previous journal is ignored and replaced on the first
        recorded move, so the journal only ever describes the most recent run."""
        self.history_file = history_file
        self.history: list[dict] = []
        self.load_error: str | None = None
        self._lock = Lock()
        if not new_session:
            self._load_history()

    def _load_history(self):
        if not self.history_file.exists():
            return
        try:
            with open(self.history_file, encoding='utf-8') as f:
                data = json.load(f)
            if not isinstance(data, list):
                raise ValueError("journal root is not a list")
            self.history = data
        except (OSError, ValueError) as e:
            # Never silently discard a log we cannot read: keep a copy and warn loudly.
            backup = self.history_file.with_name(self.history_file.name + ".corrupt")
            with contextlib.suppress(OSError):
                os.replace(self.history_file, backup)
            self.load_error = f"Undo journal {self.history_file} is unreadable ({e}); saved as {backup.name}, history is empty."
            logger.warning(self.load_error)
            warnings.warn(self.load_error, stacklevel=2)
            self.history = []

    def register_move(self, src: str, dst: str):
        """Registers a file move."""
        with self._lock:
            self.history.append({
                "action": "move",
                "src": src,
                "dst": dst,
                "timestamp": datetime.now(timezone.utc).isoformat()
            })
            self._save_history()

    def _save_history(self):
        """Writes the journal atomically. Callers must hold self._lock."""
        tmp = self.history_file.with_name(self.history_file.name + ".tmp")
        try:
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(self.history, f, indent=2)
            os.replace(tmp, self.history_file)
        except OSError as e:
            with contextlib.suppress(OSError):
                tmp.unlink()
            logger.warning(f"Could not save undo history: {e}")
            warnings.warn(f"Could not save undo history: {e}", stacklevel=2)

    def undo_last_session(self) -> list[str]:
        """Undoes the moves of the most recent run (best effort) and clears the journal."""
        results = []
        # Process from last to first (LIFO)
        for entry in reversed(self.history):
            if entry["action"] == "move":
                src = Path(entry["src"]) # Original location
                dst = Path(entry["dst"]) # Current location

                if dst.exists():
                    try:
                        # Ensure original folder exists
                        src.parent.mkdir(parents=True, exist_ok=True)
                        
                        # Avoid overwriting if something was created in the original's place
                        target = src
                        counter = 1
                        while target.exists():
                            target = src.parent / f"{src.stem}_restored_{counter}{src.suffix}"
                            counter += 1
                        
                        shutil.move(str(dst), str(target))
                        results.append(f"Restored: {dst.name} -> {target}")
                        
                        # Remove destination folder if it became empty
                        try:
                            dst.parent.rmdir()
                        except OSError:
                            pass
                    except Exception as e:  # noqa: BLE001 - per-file boundary, must not abort the whole batch
                        results.append(f"Error restoring {dst.name}: {e}")
                else:
                    results.append(f"File not found to restore: {dst}")
        
        # Clear history after undo
        self.history = []
        if self.history_file.exists():
            os.remove(self.history_file)
            
        return results

class SentinelHandler(FileSystemEventHandler):
    """Watchdog event handler."""
    def __init__(self, organizer_instance, directory: Path):
        self.organizer = organizer_instance
        self.directory = directory

    def on_created(self, event):
        if event.is_directory:
            return
        
        # Wait a bit to ensure the file was written
        time.sleep(1)
        
        file_path = Path(event.src_path)
        # Ignore temporary or system files
        if file_path.name == "undo_log.json" or file_path.name.startswith('.'):
            return

        # Process this specific file
        self.organizer.process_single_file_event(file_path, self.directory)

class Organizer:
    def __init__(self, config: dict, dry_run: bool = False):
        self.config = config
        self.others_folder = config.get("others_folder", "Others")
        self.dry_run = dry_run
        self.lock = Lock()
        
        # Lookup O(1)
        self.extension_lookup: dict[str, str] = {}
        for folder, extensions in config.get("extensions", {}).items():
            for ext in extensions:
                # Normalize extension (no dot, lower case)
                clean_ext = ext.lower().replace(".", "")
                self.extension_lookup[clean_ext] = folder

        # Undo Manager will be initialized when we know the target directory
        self.undo_manager: UndoManager | None = None
        
        # Statistics for report
        self.stats = {"moved": 0, "errors": 0, "bytes": 0, "extracted": 0}
        self.error_messages: list[str] = []
        self._source_dirs: set[Path] = set()

    def _reset_run(self) -> None:
        self.stats = {"moved": 0, "errors": 0, "bytes": 0, "extracted": 0}
        self.error_messages = []
        self._source_dirs = set()

    def _record_error(self, message: str) -> None:
        with self.lock:
            self.stats["errors"] += 1
            self.error_messages.append(message)

    def _find_folder(self, extension: str) -> str:
        # Normalize incoming extension
        clean_ext = extension.lower().replace(".", "")
        return self.extension_lookup.get(clean_ext, self.others_folder)

    def _get_archive_extensions(self) -> list[str]:
        """Returns list of extensions supported by shutil (lower case, with leading dot)."""
        extensions: list[str] = []
        for _name, exts, _description in shutil.get_unpack_formats():
            extensions.extend(e.lower() for e in exts)
        return extensions

    def _archive_suffix(self, file_path: Path) -> str | None:
        """Longest supported archive suffix of the file name, matched case-insensitively."""
        name = file_path.name.lower()
        matches = [e for e in self._get_archive_extensions() if name.endswith(e) and len(name) > len(e)]
        return max(matches, key=len) if matches else None

    @staticmethod
    def _archive_format(suffix: str | None) -> str | None:
        """shutil format name for a suffix (shutil itself only matches lower-case suffixes)."""
        for format_name, exts, _description in shutil.get_unpack_formats():
            if suffix in [e.lower() for e in exts]:
                return format_name
        return None

    def is_archive(self, file_path: Path) -> bool:
        return self._archive_suffix(file_path) is not None

    @staticmethod
    def _create_unique_folder(base_directory: Path, folder_name: str) -> Path:
        """Creates base_directory/folder_name, or folder_name_1, _2... if it already exists.

        mkdir without exist_ok is atomic, so an existing folder is never reused or overwritten.
        """
        counter = 0
        while True:
            candidate = base_directory / (folder_name if counter == 0 else f"{folder_name}_{counter}")
            try:
                candidate.mkdir()
            except FileExistsError:
                counter += 1
                continue
            return candidate

    def _decompress_single_file(self, file_path: Path, base_directory: Path) -> str:
        """Decompresses a file into a new folder named after it (never into an existing one)."""
        try:
            suffix = self._archive_suffix(file_path)
            folder_name = file_path.name[: len(file_path.name) - len(suffix)] if suffix else file_path.stem

            if self.dry_run:
                msg = f"[SIMULATION] Would decompress: '{file_path.name}' to '{folder_name}/'"
                logger.debug(msg)
                return msg

            output_folder = self._create_unique_folder(base_directory, folder_name)
            try:
                shutil.unpack_archive(str(file_path), str(output_folder), format=self._archive_format(suffix))
            except BaseException:
                # Do not leave an empty folder behind for a corrupt archive.
                with contextlib.suppress(OSError):
                    output_folder.rmdir()
                raise

            with self.lock:
                self.stats["extracted"] += 1
                self.stats["bytes"] += file_path.stat().st_size

            return f"Decompressed: {file_path.name} -> {output_folder.name}/"

        except Exception as e:  # noqa: BLE001 - per-file boundary, must not abort the whole batch
            message = f"{file_path.name}: could not decompress ({e!s})"
            self._record_error(message)
            return f"ERROR decompressing {message}"

    @staticmethod
    def _reserve_destination(target_folder: Path, name: str) -> Path:
        """Atomically claims a free file name in target_folder.

        The name is reserved by creating an empty placeholder with O_CREAT | O_EXCL, which
        the OS guarantees to succeed for exactly one caller, so concurrent workers (or other
        processes) can never pick the same destination. The caller must overwrite the
        placeholder (os.replace) or remove it.
        """
        stem, suffix = Path(name).stem, Path(name).suffix
        counter = 0
        while True:
            candidate = target_folder / (name if counter == 0 else f"{stem}_{counter}{suffix}")
            try:
                fd = os.open(candidate, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                counter += 1
                continue
            os.close(fd)
            return candidate

    @staticmethod
    def _replace_file(src: str, dst: str) -> None:
        """Moves src over the reserved placeholder dst (atomic on the same filesystem)."""
        try:
            os.replace(src, dst)
        except OSError:
            # Cross-device move: copy then delete the source.
            shutil.copy2(src, dst)
            os.unlink(src)

    def _move_single_file(self, file_path: Path, folder_name: str, base_directory: Path) -> str:
        """Moves file, updates stats and registers undo."""
        if file_path.name.startswith('.') or file_path.name == "undo_log.json":
            return f"Ignored: {file_path.name}"

        try:
            target_folder = base_directory / folder_name
            file_size = file_path.stat().st_size
            
            if self.dry_run:
                msg = f"[SIMULATION] Would move: '{file_path.name}' to '{folder_name}'"
                logger.debug(msg)
                return msg

            target_folder.mkdir(parents=True, exist_ok=True)

            src_str = str(file_path.resolve())
            destination_path = self._reserve_destination(target_folder, file_path.name)
            dst_str = str(destination_path.resolve())

            try:
                self._replace_file(src_str, dst_str)
            except BaseException:
                # Give the reserved name back so a failed move leaves no stray empty file.
                with contextlib.suppress(OSError):
                    destination_path.unlink()
                raise

            # Register Undo and Stats
            if self.undo_manager:
                self.undo_manager.register_move(src_str, dst_str)
            
            with self.lock:
                self.stats["moved"] += 1
                self.stats["bytes"] += file_size
                self._source_dirs.add(file_path.parent)
                
            return f"Success: {file_path.name}"
            
        except Exception as e:  # noqa: BLE001 - per-file boundary, must not abort the whole batch
            message = f"{file_path.name}: could not move ({e!s})"
            self._record_error(message)
            return f"ERROR: {message}"

    def process_single_file_event(self, file_path: Path, base_directory: Path):
        """Processes a single file (used by Sentinel)."""
        if not file_path.exists():
            return
            
        folder = self._find_folder(file_path.suffix)
        res = self._move_single_file(file_path, folder, base_directory)
        if "Success" in res:
            logger.info(f"[Sentinel] {res}")

    # Directories that are never descended into when recursing (besides hidden ones).
    SKIP_DIR_NAMES = frozenset({"node_modules", "__pycache__"})
    _DATE_FOLDER_RE = re.compile(r"^\d{2}-\d{2}-\d{4}$")

    def _is_output_folder(self, name: str) -> bool:
        """True for the folders this tool creates at the root (categories, Others, date folders)."""
        return (
            name == self.others_folder
            or name in self.config.get("extensions", {})
            or bool(self._DATE_FOLDER_RE.match(name))
        )

    def _get_files(self, directory: Path, recursive: bool):
        if not recursive:
            for f in sorted(directory.iterdir()):
                if f.is_file() and f.name != "undo_log.json":
                    yield f
            return

        for root, dirs, files in os.walk(directory):
            is_root = Path(root) == directory
            # Prune in place: hidden dirs (.git, ...), known heavy dirs and our own output folders.
            dirs[:] = sorted(
                d for d in dirs
                if not d.startswith(".")
                and d not in self.SKIP_DIR_NAMES
                and not (is_root and self._is_output_folder(d))
            )
            for name in sorted(files):
                if name != "undo_log.json":
                    yield Path(root) / name

    def organize_by_extension(self, directory: Path, recursive: bool = False, remove_empty: bool = False, progress_callback: Callable | None = None) -> None:
        self.undo_manager = UndoManager(directory / "undo_log.json", new_session=True)
        self._reset_run()
        
        files = list(self._get_files(directory, recursive))
        if not files:
            return

        with ThreadPoolExecutor() as executor:
            futures = []
            for file_path in files:
                folder = self._find_folder(file_path.suffix)
                futures.append(executor.submit(self._move_single_file, file_path, folder, directory))
            
            for future in futures:
                if check_esc_pressed():
                    logger.warning("Operation aborted by user (ESC pressed).")
                    flush_input()
                    executor.shutdown(wait=False, cancel_futures=True)
                    return

                res = future.result()
                if self.dry_run:
                    console.print(f"[yellow]{res}[/yellow]")
                
                if progress_callback:
                    progress_callback()

        if remove_empty:
            self._remove_empty_folders(directory)

    def organize_by_date(self, directory: Path, recursive: bool = False, remove_empty: bool = False, progress_callback: Callable | None = None) -> None:
        self.undo_manager = UndoManager(directory / "undo_log.json", new_session=True)
        self._reset_run()

        files = list(self._get_files(directory, recursive))
        if not files:
            return

        with ThreadPoolExecutor() as executor:
            futures = []
            for file_path in files:
                created_at = datetime.fromtimestamp(file_path.stat().st_ctime)  # noqa: DTZ006 - intentionally local time, folders are named by the user's local calendar date
                folder = created_at.strftime('%d-%m-%Y')
                futures.append(executor.submit(self._move_single_file, file_path, folder, directory))
            
            for future in futures:
                if check_esc_pressed():
                    logger.warning("Operation aborted by user (ESC pressed).")
                    flush_input()
                    executor.shutdown(wait=False, cancel_futures=True)
                    return

                res = future.result()
                if self.dry_run:
                    console.print(f"[yellow]{res}[/yellow]")

                if progress_callback:
                    progress_callback()

        if remove_empty:
            self._remove_empty_folders(directory)

    def decompress_files(self, directory: Path, recursive: bool = False, progress_callback: Callable | None = None) -> None:
        """Batch decompresses files."""
        self._reset_run()
        
        archive_files = [f for f in self._get_files(directory, recursive) if self.is_archive(f)]

        if not archive_files:
            return

        with ThreadPoolExecutor() as executor:
            futures = []
            for file_path in archive_files:
                futures.append(executor.submit(self._decompress_single_file, file_path, directory))
            
            for future in futures:
                if check_esc_pressed():
                    logger.warning("Operation aborted by user (ESC pressed).")
                    flush_input()
                    executor.shutdown(wait=False, cancel_futures=True)
                    return

                res = future.result()
                if self.dry_run:
                    console.print(f"[yellow]{res}[/yellow]")

                if progress_callback:
                    progress_callback()

    def _remove_empty_folders(self, directory: Path):
        """Removes folders emptied by this run: the source folders of moved files (and their
        now-empty parents), never the root and never folders this run did not touch."""
        if self.dry_run:
            return
        root = directory.resolve()
        for source_dir in sorted(self._source_dirs, key=lambda p: len(p.parts), reverse=True):
            current = source_dir.resolve()
            while current != root and root in current.parents:
                try:
                    current.rmdir()
                except OSError:
                    break  # not empty (or gone): stop climbing
                current = current.parent

    def start_sentinel(self, directory: Path):
        """Starts continuous monitoring mode."""
        if not HAS_WATCHDOG:
            logger.error("'watchdog' library not installed.")
            return

        self.undo_manager = UndoManager(directory / "undo_log.json", new_session=True)
        event_handler = SentinelHandler(self, directory)
        observer = Observer()
        observer.schedule(event_handler, str(directory), recursive=False)
        observer.start()
        
        try:
            while True:
                time.sleep(1)
                if check_esc_pressed():
                    break
        except KeyboardInterrupt:
            pass
        finally:
            observer.stop()
            observer.join()

    def undo_operation(self, directory: Path) -> list[str]:
        """Wrapper for undo manager."""
        mgr = UndoManager(directory / "undo_log.json")
        if mgr.load_error:
            return [f"ERROR: {mgr.load_error}"]
        return mgr.undo_last_session()
