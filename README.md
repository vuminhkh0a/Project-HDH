# Project OS - Mouse & keyboard recorder

A local Windows recorder/replayer using the
[Win32 Hooks API](https://learn.microsoft.com/en-us/windows/win32/winmsg/hooks)
(`WH_KEYBOARD_LL`, `WH_MOUSE_LL`, `SendInput`).

## Features & instructions

- Record keyboard, mouse movement, clicks and wheel with per-event delays.
- Mouse sampling interval is configurable in milliseconds.
- Replay with pause/resume, 0.5×/1×/2× speed, 1–100 loops and optional fixed delay.
- Hotkeys: **F8** record, **F9** replay, **F7** pause/resume, **F10** stop.
- Recordings are saved automatically as `records/file_1.json`, `file_2.json`, ...

## Installation

Clone the repository, enter its folder, then install dependencies.

```bat
git clone https://github.com/vuminhkh0a/Project-HDH.git
cd Project-HDH
python -m pip install -r requirements.txt
```

## Run

```bat
run.bat
```

If `.venv\Scripts\python.exe` exists, the script uses it; otherwise it uses
`python` from PATH. Follow the link Streamlit prints in the terminal.

## Project structure

```text
Project OS/
├─ record.py       # hooks, recorder, records storage
├─ replay.py       # replay engine, player thread and control
├─ app.py          # Streamlit interface
├─ records/        # recording files, created automatically
├─ requirements.txt
├─ run.bat
└─ README.md
```
---