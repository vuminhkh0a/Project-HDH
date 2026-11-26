# Project OS - Mouse & keyboard recorder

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
- Recordings are stored in `records/` as `file_1.json`, `file_2.json`, ...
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
├─ record.py       # Win32 hooks, recorder and records storage
├─ replay.py       # replay thread and engine control
├─ app.py          # Streamlit interface (Record and Replay tabs)
├─ records/        # one folder for all recording JSON files
├─ requirements.txt
├─ run.bat
└─ README.md
```

## Operating-system concepts

- **Hooks as event handlers:** low-level Win32 hooks capture input without polling.
- **Threads:** a hook thread, a control worker, the replay thread and the Streamlit thread.
- **Synchronization:** a recorder lock and a replay lock/event protect shared state.
- **Scheduling:** replay uses a monotonic clock; pause, speed, loops and delay adjust
  the timeline without accumulated drift.
- **Resource limits:** 30 minutes / 200,000 events per recording and release-all on exit.

---

**Group 12**
