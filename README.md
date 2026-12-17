# Project OS - Mouse & keyboard recorder

A local Windows recorder/replayer using the
[Win32 Hooks API](https://learn.microsoft.com/en-us/windows/win32/winmsg/hooks)
(`WH_KEYBOARD_LL`, `WH_MOUSE_LL`, `SendInput`) with a Streamlit interface.

## Features & instructions

- Record keyboard events (key down/up with virtual key, scan code and extended flag) and mouse events (movement, left/right/middle/x1/x2 buttons and wheel) with per-event delays.
- Mouse movement sampling is configurable from 1 to 1000 ms (default 10 ms) in the Record tab.
- Recording stops automatically after 200,000 events or 30 minutes.
- Recordings are saved automatically and atomically as `records/file_1.json`, `file_2.json`, ... using the next available number, so existing files are never overwritten.
- Replay with pause/resume, 0.5×/1×/2× speed, 1–100 loops, optional delay between actions (0–60 s; 0 keeps recorded timing) and a 1.5 s start delay. Mouse coordinates are scaled to the current screen geometry.
- Stopping a replay releases any keys or mouse buttons that are still pressed.
- Global hotkeys: **F8** start/stop recording, **F9** replay the last recording (or the newest saved file), **F7** pause/resume during replay, **F10** stop recording/replay. Hotkeys and injected replay events are not recorded.
- Streamlit UI with Record and Replay tabs, live status, replay action log, replay settings (speed, loops, action delay) and a Stop button.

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

`run.bat` disables Streamlit usage-statistics collection and runs
`python -m streamlit run app.py`. If `.venv\Scripts\python.exe` exists, the
script uses it; otherwise it uses `python` from PATH. Open the URL Streamlit
prints in the terminal (usually `http://localhost:8501`).

Then choose a recording in the Replay tab and press **Play** (or **F9** to
replay the newest one after the 1.5 s start delay).

## Project structure

```text
Project-HDH/
├─ app.py
├─ record.py
├─ replay.py
├─ records/           # saved/sample recordings (file_N.json)
├─ requirements.txt
├─ run.bat
├─ Group12-OS-project-report.pdf
└─ README.md
```
---
