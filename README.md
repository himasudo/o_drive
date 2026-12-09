# o_drive

One place to see, and free up, the space on your laptop, your Android phone and tablet, and all your Google Drive accounts.

Storage is spread thin: the phone is full while the tablet has room, the same photos sit on three devices and two Drive accounts, and gigabytes go to caches, old installers and build folders nobody needs. o_drive puts every device and account on one page, says what is taking the space, marks what is safe to remove because a copy exists somewhere else, and suggests where to move things.

## Principles

- **Local.** It runs on your laptop and serves its page on `127.0.0.1`. The index of your files stays on your laptop and is never uploaded or committed.
- **Free.** No paid service. Android devices are reached over Wi-Fi with `adb` (Android's wireless debugging), Google Drive through `rclone`.
- **Nothing is deleted outright.** Scanning only reads. Removing goes through a holding area first, so every removal can be undone until you empty it.
- **Setup happens on the page.** Pairing a phone and adding a Google account are done from the dashboard, not the terminal.

## Roadmap

1. **Laptop** — scan the laptop's disks into a local index; flag caches, `node_modules`, virtual environments, build output, old installers and the trash; a page with each device's space and the biggest folders.
2. **Google Drive** — add any number of Google accounts from the page; each account's quota split into Drive, Drive trash, and Gmail plus Photos; every Drive file with its size and checksum.
3. **Android** — pair a phone or tablet from the page over Wi-Fi; free and used space, each app's size and cache, and every file in shared storage.
4. **Duplicates** — the same file in more than one place, across every device and account, with "safe to remove: a copy is on X".
5. **Cleanup** — remove through the holding area; clear the app caches on a phone.
6. **Balancing** — suggest moves from a full device to one with room, and make them, checking the copy before the original goes.

## Requirements

- Python 3.11 or newer, on Linux
- `adb` for phones and tablets, `rclone` for Google Drive: `sudo apt install adb rclone`

## Usage

- `o_drive scan [PATH ...]` scans the given folders (default: your home folder) into the local index.
- `o_drive summary` prints the latest scan and what could be freed.
- `o_drive serve [--port N]` serves the page on `127.0.0.1` (default port 8765). Open the printed address in your browser; it includes the access token.

## Development

```bash
python3 -m unittest discover -s tests
```

The tests never touch a real device, account or network: `adb` and `rclone` are replaced by fake scripts. See [AGENTS.md](AGENTS.md) for the rules the code follows.

## License

MIT
