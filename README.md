# Project OS - Group 12

A local Windows mouse and keyboard recorder/replayer built with the
[Win32 Hooks API](https://learn.microsoft.com/en-us/windows/win32/winmsg/hooks)
(`WH_KEYBOARD_LL`, `WH_MOUSE_LL`) and `SendInput`.

## Features

- Global keyboard, mouse movement, click and wheel recording with per-event delays.
- Replay with pause/resume, 0.5×/1×/2× speed, 1–100 loops and an optional fixed delay
  between actions.
- Scrollable action log during replay; the full executed log remains after the replay
  ends and is cleared only by the next replay.
- Fixed global hotkeys: **F8** record toggle, **F9** replay, **F7** pause/resume,
  **F10** emergency stop.
- Recordings are stored in `records/` as `file_1.json`, `file_2.json`, ... (oldest first).
- No network access, no persistence outside the project folder, visible operation only.

## Installation

Install Python 3.11 or newer, then run this command in the project folder.

```bat
python -m pip install -r requirements.txt
```

## Run

Start the local Streamlit app with this command.

```bat
run.bat
```

The app opens at <http://localhost:8501>.

## Project structure

```text
Project OS/
├─ record.py       # Win32 hooks, recorder, records, audit log, LRU cache
├─ replay.py       # replay thread, engine, priority control queue, pause/loop/speed
├─ app.py          # Streamlit interface (Record and Replay tabs)
├─ records/        # one folder for all recording JSON files and audit.log
├─ requirements.txt
├─ run.bat
└─ README.md
```



