# parallel-file-organizer

[![Python](https://img.shields.io/badge/Python-3.11+-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

Small command-line tool that sorts the files of a folder into category folders — by extension or by creation date — using a thread pool for the moves, with optional directory watching, archive batch extraction and a **best-effort undo journal**. Developed on Windows; the test suite also runs on Linux in CI.

It offers an interactive console menu and a one-shot mode (`--path`, optionally `--dry-run`) for scripting.

---

## Key Capabilities

- **Extension-Based Organization:** Classifies files into 13 category folders (Images, Audio, Video, Documents, Data, Archives, Executables, Code, Web, Database, Config, Ebooks, Misc) via an O(1) extension→folder lookup map.
- **Date-Based Organization:** Groups files into `%d-%m-%Y` folders using filesystem creation timestamps.
- **Parallel Batch Processing:** File moves run through a `ThreadPoolExecutor` with lock-protected statistics. Destination names are reserved atomically (`O_CREAT | O_EXCL`), so same-named files from different folders get `name_1`, `name_2`... instead of overwriting each other. Threads help with I/O-bound moves; no throughput benchmarks have been made.
- **Real-Time Monitoring (Sentinel):** A `watchdog` `Observer` watches a directory and auto-organizes new files as they arrive — with ESC-key abort support (Windows only).
- **Best-effort Undo:** Every move of the most recent run is journaled to `undo_log.json` (each run starts a new journal, so undo only reverts the last run). Undo restores files LIFO with collision-safe naming (`_restored_N`) and removes emptied destination folders. It is not transactional: there is no rollback if undo itself fails halfway, and a journal that cannot be read is kept as `undo_log.json.corrupt` with a warning instead of being replaced.
- **Archive Extraction:** Batch decompression of `.zip`, `.tar`, `.gz`, `.bz2`, `.xz`, and more, with case-insensitive suffix matching and double extensions (`.tar.gz`). Each archive is extracted into a new folder named after it (`name_1` if that folder exists). Extraction is **not** journaled and cannot be undone.
- **Operator Safety:** ESC-key interrupt (Windows) stops waiting on queued work; moves already in progress are not rolled back. `--dry-run` previews a run without touching anything.
- **Recursive & Cleanup Modes:** Optional recursive traversal (skips hidden folders such as `.git`, `node_modules`, `__pycache__` and the tool's own category/date folders at the root) and removal of the folders emptied by the run.

---

## Tech Stack

| Layer          | Technology                  |
| :------------- | :-------------------------- |
| Language       | Python >= 3.11              |
| Concurrency    | `concurrent.futures` (thread pool) |
| CLI / UI       | Rich (panels, tables, live progress) |
| File Watching  | watchdog (`Observer`)       |
| GUI Prompt     | tkinter (folder picker)     |
| Packaging      | PyInstaller (single-binary) |
| Testing        | unittest-style tests, run with pytest |

---

## Architecture

```text
┌──────────────────────────────────────────────────────┐
│                      CLI Layer                        │
│  app/cli.py — argparse (--path) + Rich interactive    │
│              menu (organize / decompress / watch /    │
│              undo / exit)                             │
└──────────────────────────┬───────────────────────────┘
                           │
┌──────────────────────────▼───────────────────────────┐
│                   Core Engine                         │
│  app/core.py                                          │
│  ├── Organizer                                       │
│  │     ├── organize_by_extension()  (ThreadPool)      │
│  │     ├── organize_by_date()       (ThreadPool)      │
│  │     ├── decompress_files()                         │
│  │     └── start_sentinel()         (watchdog)        │
│  └── UndoManager                                      │
│        └── undo_last_session()  (best-effort journal) │
└──────────────────────────┬───────────────────────────┘
                           │
┌──────────────────────────▼───────────────────────────┐
│                Configuration & Helpers                │
│  config.json (extension rules)                        │
│  app/utils.py (logging, input, app path resolution)   │
└──────────────────────────────────────────────────────┘
```

### Project Structure

```text
parallel-file-organizer/
├── main.py                # Entry point
├── config.json            # Extension classification rules
├── app/
│   ├── core.py            # Organizer, UndoManager, SentinelHandler
│   ├── cli.py             # Argument parsing + interactive menu
│   └── utils.py           # Logging, input handling, path resolution
├── tests/                 # Test suite
└── requirements.txt
```

---

## Getting Started

### Prerequisites

- Python >= 3.11
- Git

### Installation

```bash
git clone https://github.com/gabaoun/parallel-file-organizer.git
cd parallel-file-organizer

python -m venv .venv
# Windows
.venv\Scripts\activate
# Linux/macOS
source .venv/bin/activate

pip install -r requirements.txt
```

### Usage

**Automation mode** — organize the top level of a directory by extension (non-recursive) and print a report:

```bash
python main.py --path "C:\Users\you\Downloads"

# preview only, nothing is moved
python main.py --path "C:\Users\you\Downloads" --dry-run
```

**Interactive mode** — launch the menu-driven console (folder picker + operation selection):

```bash
python main.py
```

The interactive menu supports: organize by extension, organize by date, batch decompress, sentinel watch mode, and undo last session. ESC (Windows) aborts a running operation.

### Building a Standalone Binary

Package the application into a single executable (no Python runtime required on the target machine):

```bash
python -m PyInstaller --onefile --name OsCabaOrganiza main.py

# Run the generated executable
./dist/OsCabaOrganiza.exe
```

Prebuilt binaries are published on the [releases page](https://github.com/gabaoun/parallel-file-organizer/releases).

---

## Configuration

Classification rules are driven by `config.json`. Place a custom file alongside the executable or in the project root to override defaults.

| Key              | Type     | Description                                                        |
| :--------------- | :------- | :----------------------------------------------------------------- |
| `extensions`     | object   | Maps category folder names to arrays of lowercase file extensions. |
| `others_folder`  | string   | Destination folder name for unclassified extensions.               |

Example:

```json
{
    "extensions": {
        "Images": ["jpg", "jpeg", "png", "gif", "bmp", "webp", "svg"],
        "Audio":  ["mp3", "wav", "aac", "flac", "ogg"]
    },
    "others_folder": "Others"
}
```

---

## CLI Reference

| Argument | Description                                                        |
| :------- | :----------------------------------------------------------------- |
| `--path` | Target directory (must exist). When provided, runs a one-shot, non-recursive extension-based organization and exits. |
| `--dry-run` | With `--path`: show what would be done without changing anything. |

---

## Testing

```bash
pip install pytest ruff mypy
pytest tests/
ruff check .
mypy app/ main.py
```

CI runs the tests on ubuntu-latest and windows-latest (Python 3.11 and 3.13) plus ruff and mypy.

---

## Limitations

- Undo is best effort: it reverts only the most recent run's moves, only for files still at their recorded destination, and does not cover archive extraction. A failed or interrupted undo is not rolled back.
- Files are moved one by one; an interrupted run (crash, ESC) leaves a partially organized folder, with the journal reflecting the moves done so far.
- Cross-device moves fall back to copy-then-delete, which is not atomic.
- Date mode uses the creation timestamp reported by the OS (`st_ctime`), which on Linux is the inode change time, not the creation time.
- The journal lives in the folder you organize; undo only knows about the last run in that folder.
- Sentinel mode watches the top level only, and ESC handling exists only on Windows.
- No throughput benchmarks exist; the thread pool is not claimed to be faster than a sequential loop.

---

## License

Distributed under the **MIT** License. See `LICENSE` for details.
