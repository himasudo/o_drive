# Working on o_drive

o_drive shows and frees up storage across a Linux laptop, Android devices (over `adb`) and Google Drive accounts (through `rclone`). The README's roadmap is the order of work.

## Rules

- **Python 3.11+, standard library only.** No third-party packages, at run time or in tests.
- **The page is plain HTML, CSS and JavaScript** in `o_drive/web/`, served by the standard library's HTTP server. No build step, no framework, no files fetched from the internet.
- **The server listens on 127.0.0.1 only.** Every API request needs the token the server prints at start.
- **The index is SQLite**, at `$XDG_DATA_HOME/o_drive/index.db` (default `~/.local/share/o_drive/index.db`), created with mode 0600. Nothing in it goes into the repository.
- **Scanning only reads.** No code deletes, moves or changes a user's file, except the holding-area code (roadmap step 5), and only for files the user chose on the page.
- **External programs go through one module each** (`adb`, `rclone`): fixed argument lists, never a shell string, always a timeout, and the program's path configurable. A missing program is reported on the page, not as a crash.
- **Scanning scales.** A disk can have millions of files: stream rows into the index in batches, don't build the whole list in memory, and don't follow symlinks out of the scanned tree. Unreadable folders are skipped and counted.
- **Errors say what to do.** A message names what failed and the next step.

## Tests

```bash
python3 -m unittest discover -s tests
```

- `unittest` only. Every change comes with tests.
- Under Loopn, the agent that writes the code leaves `tests/` alone: a second agent writes each task's acceptance tests before the code exists, and Loopn adds them to the pull request. So keep code easy to test from outside: functions take the folder to scan, the program path and the clock as arguments.
- Tests build their own folder trees in a temporary directory, never scan the real home folder, and never reach a real device, account or the network.
- `adb` and `rclone` are replaced by executable fake scripts in `tests/fakes/`, put first on `PATH` or passed as the program path.
- The suite runs in under a minute.

## Style

- Small modules with one job each; names that say what a thing is.
- Comments explain why, not what.
- Sizes are stored in bytes and shown in decimal units (1.5 GB) by one shared helper.
