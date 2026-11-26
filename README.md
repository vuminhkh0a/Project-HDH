# Project OS - Mouse & keyboard recorder

A local Windows recorder/replayer using the
[Win32 Hooks API](https://learn.microsoft.com/en-us/windows/win32/winmsg/hooks)
(`WH_KEYBOARD_LL`, `WH_MOUSE_LL`) and `SendInput`.

## Features

- Record keyboard, mouse movement, clicks and wheel with per-event delays.
- Mouse sampling interval is configurable in milliseconds.
- Replay with pause/resume, 0.5×/1×/2× speed, 1–100 loops and optional fixed delay.
- Scrollable action log; it stays after replay and clears only on the next replay.
- Fixed hotkeys: **F8** record, **F9** replay, **F7** pause/resume, **F10** stop.
- Recordings are saved automatically as `records/file_1.json`, `file_2.json`, ...
- Local only; no network access.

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
├─ record.py       # hooks, recorder, records storage
├─ replay.py       # replay thread and engine control
├─ app.py          # Streamlit interface (Record and Replay tabs)
├─ records/        # recording files; created automatically
├─ requirements.txt
├─ run.bat
└─ README.md
```

## Operating-system concepts

- **Hooks as event handlers:** no polling; input is captured from Win32 callbacks.
- **Threads:** hook thread, control worker, replay thread and Streamlit thread.
- **Synchronization:** recorder lock and replay lock/event protect shared state.
- **Scheduling:** monotonic timing with pause, speed, loops and delay.
- **Resource limits:** 30 minutes / 200,000 events per recording.
- **Release on exit:** held keys and mouse buttons are released on stop.

---

**Group 12**
