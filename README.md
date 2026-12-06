# StorageLens

A read-only storage analyzer and health checker for macOS. It needs only the
Python 3 that ships with the Xcode Command Line Tools (tested with 3.9.6 on
macOS 26.6.2, Apple silicon) and no extra packages.

* **Explorer**: a treemap of your home folder, sized by space actually used on disk.
* **Summary tiles**: free after cleanup, safe to remove, needs review, not scanned.
* **Recommendations**: package caches, build outputs, AI models, emulators and
  more, each marked *safe* or *review*, which build a cleanup **script**.
* **Health checks**: read-only signs of APFS file-system damage, a broken
  system seal, a failing SSD, stale snapshots or a broken Spotlight index.
* **Agent interface**: a versioned JSON report with a JSON Schema, flat
  metrics, a report diff, stable exit codes and a local JSON API.

StorageLens never deletes, moves or repairs anything. Cleanup is a bash
script you read first; it is a dry run unless you run it with `DRY_RUN=0`.

![StorageLens explorer](docs/screenshot.png)

## Install

You need macOS 11 or later and Python 3.9+. The Python that comes with
Apple's Command Line Tools works (`xcode-select --install` if `python3` asks
you to install them).

```bash
git clone https://github.com/minulo/memory-health-tracker.git
cd memory-health-tracker
make install        # builds StorageLens.app and copies it to ~/Applications
open ~/Applications/StorageLens.app
```

The app starts a local server on 127.0.0.1:8765 and opens the explorer in your
browser. Use **Quit** on the page to stop it. Its log is
`~/Library/Logs/StorageLens.log`.

Without building the app:

```bash
make run            # same as: python3 -m storagelens serve --open
make setup          # optional: a .venv with the `storagelens` command and dev tools
make test
make help           # every target
```

### Seeing everything

macOS privacy protection blocks folders such as Desktop, Documents and
Downloads until you allow access. To scan them, add StorageLens (or Terminal,
if you run it from there) under System Settings > Privacy & Security >
Full Disk Access. Blocked folders are listed in the report, never silently
skipped.

### Unsigned app

The app is ad-hoc signed, not signed with an Apple Developer ID. An app you
build yourself with `make install` opens normally. If you share
`dist/StorageLens.zip` (from `make zip` or the CI artifact), the other person
will need to allow it once: open it, then go to System Settings > Privacy &
Security and click **Open Anyway**.

## Command line

```bash
python3 -m storagelens serve --open                      # the app, from a terminal
python3 -m storagelens scan ~ -o report.json --health   # JSON report + summary on stderr
python3 -m storagelens health                            # health checks only (exit 0 ok, 1 warn, 2 fail)
python3 -m storagelens cleanup report.json --safe -o cleanup.sh
bash cleanup.sh                  # dry run: prints what it would do
DRY_RUN=0 bash cleanup.sh        # only after you have read it
python3 -m storagelens metrics report.json --format prom
python3 -m storagelens diff old.json new.json            # what grew between two scans
python3 -m storagelens schema                            # the report's JSON Schema
```

Folders protected by macOS privacy controls (Desktop, Documents, Downloads,
Mail and others) are listed as unreadable unless the app running the scan,
for example Terminal, has Full Disk Access in System Settings > Privacy &
Security. They are reported in `scan.unreadable`, not silently skipped.

## What "corruption" means here

| Thing | What it is | Checked by |
| --- | --- | --- |
| APFS metadata | The B-trees, object map and checkpoints that record where every file lives | `fsck_history` (past fsck_apfs results in `/var/log/fsck_apfs.log`), `log_errors` (APFS errors/faults in the system log), opt-in `--deep` (`diskutil verifyVolume`) |
| System seal | A cryptographic hash over the read-only system volume; macOS boots from a sealed snapshot of it | `system_seal` reads *Snapshot Sealed* from `diskutil apfs list` |
| SSD | The flash hardware | `disk_smart` (`SMARTStatus` from `diskutil info -plist /`), kernel `I/O error` lines in `log_errors` |
| Spotlight index | The search database (`mds`) builds over your files; not part of the file system | `spotlight` (`mdutil -s`), `mds` faults in `log_errors` |
| Snapshots | Point-in-time copies that keep deleted files' blocks allocated | `local_snapshots` (`tmutil listlocalsnapshots /`) |
| RAM | Memory chips | Out of scope. Use Apple Diagnostics. |

Nothing in the default checks needs `sudo`. `--deep` runs `diskutil verifyVolume`
on the live Data volume; `man fsck_apfs` warns live verification "may cause
your system to stop responding", so it never runs unless you pass `--deep`.

## Sizes

Sizes are allocated bytes (`st_blocks * 512`), the same measure `du` uses by
default. Hard links count once, symlinks are not followed, and other mounted
volumes are not entered. APFS clones are counted in full each time, because
`stat()` cannot see shared blocks, so totals can be slightly high for cloned
files.

See [AGENTS.md](AGENTS.md) for the machine interface.

## Project layout

| Path | What |
| --- | --- |
| `storagelens/` | The Python package: scanner, rules, health checks, report, server, UI |
| `storagelens/ui/index.html` | The explorer (one file, no build step) |
| `storagelens/report.schema.json` | JSON Schema of the report |
| `scripts/build_app.sh` | Builds `dist/StorageLens.app` |
| `assets/` | App icon (`icon.svg` source, 1024px render, `AppIcon.icns`) |
| `tests/` | Unit tests, including an app-bundle build test |
