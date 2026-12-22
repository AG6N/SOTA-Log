# SOTA-Log

A small console (curses) logger for [Summits On The Air](https://www.sota.org.uk/)
activations, wrapped for easy local use. The whole app is a single Python file,
[`sotalog.py`](sotalog.py), and it uses nothing outside the standard library
(Python 3.8+).

Upstream: <https://github.com/AG6N/SOTA-Log> (kept as the `origin` remote so you
can pull updates — see [Updating](#updating)).

## Features

- Setup screen for station callsign, summit reference, and activation date (UTC).
- One QSO per Enter on the logging screen; band/mode stick between QSOs.
- The ADIF file is rewritten atomically after every change, so a crash or dead
  battery never costs you the log.
- Re-running with the same callsign/summit/date resumes the existing log.
- Exported logs are standard ADIF (3.1.4), ready for Logbook of The World,
  Club Log, etc.

## Requirements

- Python 3.8 or newer (standard library only — no `pip install` needed).
- A terminal with curses support (any normal Linux/macOS terminal; not cmd.exe).

## Usage

Start (or resume) an activation:

```sh
./run.sh                 # logs to ~/sota-logs by default
./run.sh -d /path/to/logs
python3 sotalog.py       # equivalent, without the helper
```

Re-open a previously written log to edit it:

```sh
./run.sh --load ~/sota-logs/W6ABC_W6-CT-001_20261222.adi
```

Options:

| Flag | Meaning | Default |
| ---- | ------- | ------- |
| `-d`, `--dir LOGDIR` | directory where ADIF logs are stored | `~/sota-logs` |
| `-l`, `--load FILE.adi` | re-open an existing log written by this program | — |

### Keybindings

Logging screen:

| Key | Action |
| --- | ------ |
| Enter | log the QSO |
| Tab / Down | next field |
| Left/Right | cycle band or mode |
| Ctrl-U | clear field |
| F3 | edit the selected QSO (in list view) |
| F4 | delete last QSO |
| Esc | quit |

QSO list (`F3`): Up/Dn/PgUp/PgDn/Home/End to select, Enter to edit the selected
QSO, F4/Del to delete it, Esc to go back.

Edit mode: Enter saves changes, Esc cancels, Tab moves between fields, Ctrl-U
clears a field.

## Files

- `sotalog.py` — the entire application (upstream source, unmodified).
- `run.sh` — convenience wrapper that runs `sotalog.py` with Python 3
  (uses `.venv/` automatically if one exists).
- Logs themselves are written to `~/sota-logs` by default and are **not** part
  of this repo.

## Updating from upstream

This clone keeps `origin` pointed at the upstream repository, so pulling new
versions is a normal git pull:

```sh
git pull origin main
```

If you have local commits (like the wrapper files in this repo) and the pull
reports conflicts, rebase them on top:

```sh
git pull --rebase origin main
```
