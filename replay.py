"""Replay engine: Win32 input player, control queue and engine state.

OS concepts: threads (ch3-4), mutex and condition variable (ch6),
producer-consumer queue (ch7), Win32 SendInput I/O (ch12/ch21).
"""

import atexit
import queue
import threading
import time
from pathlib import Path

import record as w
from record import HookThread, Recorder, ScenarioStore, screen_geometry

PROJECT_ROOT = Path(__file__).resolve().parent
LOOP_GAP_S = 0.2
XBUTTON_DATA = {"x1": 1 << 16, "x2": 2 << 16}
MOVE_FLAGS = w.MOUSEEVENTF_MOVE | w.MOUSEEVENTF_ABSOLUTE | w.MOUSEEVENTF_VIRTUALDESK


def human_ms(ms):
    seconds = max(0.0, float(ms)) / 1000.0
    if seconds < 60:
        return str(round(seconds, 2)) + " s"
    return str(int(seconds // 60)) + "m " + str(round(seconds % 60, 1)) + "s"


def send(items):
    sent = w.send_inputs(items)
    if sent != len(items):
        raise OSError("SendInput inserted " + str(sent) + "/" + str(len(items)) + " events")


def key_input(vk, scan, extended, action):
    flags = w.KEYEVENTF_KEYUP if action == "up" else 0
    if scan:
        flags |= w.KEYEVENTF_SCANCODE
    if extended:
        flags |= w.KEYEVENTF_EXTENDEDKEY
    return w.key_input(0 if scan else vk, scan, flags)


def button_input(button, action, dx=0, dy=0, extra=0):
    flags = (w.BUTTON_DOWN if action == "down" else w.BUTTON_UP)[button]
    return w.mouse_input(dx, dy, XBUTTON_DATA.get(button, 0), extra | flags)


# --- Player: replay thread (only this thread sends input) ------------------

class Player(threading.Thread):
    def __init__(self, scenario, start_delay, on_done, loops=1, speed=1.0,
                 action_delay=0.0):
        threading.Thread.__init__(self, name="replay", daemon=True)
        self.scenario = scenario
        self.start_delay = max(0.0, float(start_delay))
        self.loops = max(1, int(loops))
        self.speed = min(10.0, max(0.1, float(speed)))
        self.action_delay = min(60.0, max(0.0, float(action_delay)))
        self.on_done = on_done
        self.index, self.total = 0, len(scenario.get("events", [])) * self.loops
        self.completed, self.error = False, ""
        # Condition guards pause/stop flags, progress and waits (no polling).
        self._cond = threading.Condition()
        self._paused, self._stopped = False, False
        # Touched only by this thread, so no lock is needed.
        self._pressed_keys, self._pressed_buttons = set(), set()
        self.target_geom = screen_geometry()
        self.source_geom = scenario.get("screen") or self.target_geom

    def paused(self):
        with self._cond:
            return self._paused

    def snapshot(self):
        with self._cond:
            return {"paused": self._paused, "index": self.index}

    def stop(self):
        with self._cond:
            self._stopped = True
            self._paused = False
            self._cond.notify_all()

    def toggle_pause(self):
        with self._cond:
            if self._stopped:
                return None
            self._paused = not self._paused
            self._cond.notify_all()
            return self._paused

    def run(self):
        try:
            self._play()
        except Exception as exc:
            self.error = str(exc) or exc.__class__.__name__
        finally:
            try:
                self.release_all()
            except Exception as exc:
                if not self.error:
                    self.error = str(exc)
        self.on_done(self, self.completed and not self.error, self.error)

    def _play(self):
        if self.start_delay > 0 and not self.wait_until(time.perf_counter() + self.start_delay):
            return
        events = self.scenario["events"]
        for loop in range(self.loops):
            started = time.perf_counter()
            for index, event in enumerate(events):
                if self.action_delay > 0:
                    target = started + index * self.action_delay / self.speed
                else:
                    target = started + float(event["t"]) / 1000.0 / self.speed
                if not self.wait_until(target):
                    return
                self.inject(event)
                with self._cond:
                    self.index = loop * len(events) + index + 1
            if loop < self.loops - 1 and not self.wait_until(time.perf_counter() + LOOP_GAP_S):
                return
        self.completed = True

    def wait_until(self, target):
        with self._cond:
            while True:
                if self._stopped:
                    return False
                if self._paused:
                    paused_at = time.perf_counter()
                    while self._paused and not self._stopped:
                        self._cond.wait()
                    if self._stopped:
                        return False
                    target += time.perf_counter() - paused_at
                    continue
                remaining = target - time.perf_counter()
                if remaining <= 0:
                    return True
                self._cond.wait(remaining)

    def inject(self, event):
        if event["type"] == "key":
            vk = int(event.get("vk", 0))
            scan = int(event.get("scan", 0))
            extended = bool(event.get("extended", False))
            action = event["action"]
            send([key_input(vk, scan, extended, action)])
            key = (vk, scan, extended)
            if action == "down":
                self._pressed_keys.add(key)
            else:
                self._pressed_keys.discard(key)
            return
        x, y = w.scale_point(int(event["x"]), int(event["y"]),
                             self.source_geom, self.target_geom)
        dx, dy = w.normalize_point(x, y, self.target_geom)
        action = event["action"]
        if action == "move":
            send([w.mouse_input(dx, dy, 0, MOVE_FLAGS)])
        elif action == "wheel":
            data = (int(event.get("delta", 0)) & 65535) << 16
            send([w.mouse_input(dx, dy, data, MOVE_FLAGS | w.MOUSEEVENTF_WHEEL)])
        else:
            button = event["button"]
            send([button_input(button, action, dx, dy, MOVE_FLAGS)])
            if action == "down":
                self._pressed_buttons.add(button)
            else:
                self._pressed_buttons.discard(button)

    def release_all(self):
        items = [key_input(vk, scan, ext, "up") for vk, scan, ext in self._pressed_keys]
        items += [button_input(button, "up") for button in self._pressed_buttons]
        self._pressed_keys.clear()
        self._pressed_buttons.clear()
        if items:
            send(items)


# --- Engine: state, hooks and control queue --------------------------------

class Engine:
    def __init__(self, root=None):
        self.store = ScenarioStore(root or PROJECT_ROOT)
        self.recorder = Recorder()
        self._lock = threading.Lock()  # guards all Engine shared state
        self.state, self.message, self.last_error = "idle", "", ""
        self.last_scenario = self.last_feed = self.player = None
        self.revision, self.limit_notified, self.closed = 0, False, False
        self.hook_ok = False
        self.controls = queue.Queue()  # unbounded producer-consumer buffer
        self.worker = threading.Thread(target=self.control_loop,
                                       name="control", daemon=True)
        self.hook = HookThread(self.on_key, self.on_mouse, self.on_hotkey)
        self.worker.start()
        self.hook.start()
        self.hook.ready.wait(2.0)
        with self._lock:
            self.hook_ok = self.hook.error == "" and self.hook.ready.is_set()
            if not self.hook_ok:
                self.message = "Input hooks unavailable: " + self.hook.error
        atexit.register(self.shutdown)

    def on_key(self, vk, scan, extended, down):
        with self._lock:
            recording = self.state == "recording"
        if recording:
            self.recorder.add_key(vk, scan, extended, down)
            self.maybe_limit()

    def on_mouse(self, action, x, y, button=None, delta=0):
        with self._lock:
            recording = self.state == "recording"
        if recording:
            self.recorder.add_mouse(action, x, y, button, delta)
            self.maybe_limit()

    def maybe_limit(self):
        if not self.recorder.limit_reached:
            return
        with self._lock:
            if self.limit_notified:
                return
            self.limit_notified = True
        self.controls.put("stop_record")

    def on_hotkey(self, action):
        self.controls.put(action)

    def control_loop(self):
        while True:
            action = self.controls.get()
            if action is None:
                return
            try:
                if action == "stop":
                    self.stop_all()
                elif action == "stop_record":
                    with self._lock:
                        recording = self.state == "recording"
                    if recording:
                        self._report(self.stop_recording())
                elif action == "toggle_record":
                    with self._lock:
                        recording = self.state == "recording"
                    self._report(self.stop_recording() if recording
                                 else self.start_recording())
                elif action == "play":
                    self._report(self.play_last())
                elif action == "pause":
                    self._report(self.toggle_pause())
            except Exception as exc:
                with self._lock:
                    self.last_error = "Control error: " + str(exc)
                    self.message = self.last_error

    def _report(self, result):
        if not result[0]:
            with self._lock:
                self.message = result[1]

    def start_recording(self):
        with self._lock:
            if not self.hook_ok:
                return False, "Input hooks unavailable."
            if self.state != "idle":
                return False, "Cannot start recording while " + self.state + "."
            self.recorder.start()
            self.limit_notified = False
            self.state = "recording"
            self.last_error = ""
            self.message = "Recording..."
            return True, self.message

    def stop_recording(self):
        with self._lock:
            if self.state != "recording":
                return False, "Not recording."
            self.state = "stopping"
        try:
            scenario = self.recorder.stop("", screen_geometry())
            path = self.store.save(scenario) if scenario["events"] else None
        except Exception as exc:
            with self._lock:
                self.state = "idle"
                self.last_error = "Stop recording failed: " + str(exc)
                self.message = self.last_error
                message = self.message
            return False, message
        with self._lock:
            self.state = "idle"
            if path is None:
                self.message = "Recording stopped: no events."
            else:
                self.last_scenario = scenario
                self.revision += 1
                self.message = ("Saved " + path.name + ": " +
                                str(len(scenario["events"])) + " events.")
            return True, self.message

    def play(self, scenario, start_delay=0, loops=1, speed=1.0, action_delay=0.0):
        if not scenario or not scenario.get("events"):
            return False, "Scenario has no events."
        player = Player(scenario, start_delay, self.play_done,
                        loops, speed, action_delay)
        with self._lock:
            if self.state != "idle":
                return False, "Cannot replay while " + self.state + "."
            self.player = player
            self.last_feed = None
            self.state = "playing"
            self.last_error = ""
            self.message = "Replaying."
        try:
            player.start()  # start outside the lock
        except Exception as exc:
            with self._lock:
                if self.player is player:
                    self.player = None
                    self.state = "idle"
                self.last_error = "Cannot start replay: " + str(exc)
                self.message = self.last_error
                message = self.message
            return False, message
        return True, "Replaying."

    def play_last(self):
        with self._lock:
            if self.state != "idle":
                return False, "Cannot replay while " + self.state + "."
            scenario = self.last_scenario
        if scenario is None:
            rows = self.store.list()
            if rows:
                try:
                    scenario = self.store.load(rows[0]["name"])
                except (OSError, ValueError):
                    pass
        if scenario is None:
            return False, "Nothing recorded yet."
        return self.play(scenario, 1.5)

    def toggle_pause(self):
        with self._lock:
            player = self.player
            if self.state != "playing" or player is None:
                return False, "Pause is available only while replaying."
            paused = player.toggle_pause()
            if paused is None:
                return False, "Replay is stopping."
            self.message = "Replay paused." if paused else "Replay resumed."
            return True, self.message

    def stop_playback(self):
        with self._lock:
            player = self.player if self.state == "playing" else None
            if player is None:
                return False
            self.message = "Stopping replay."
        player.stop()  # non-blocking; play_done() finishes the state change
        return True

    def stop_all(self):
        stopped = self.stop_playback()
        with self._lock:
            recording = self.state == "recording"
        if recording:
            stopped = self.stop_recording()[0] or stopped
        with self._lock:
            if not stopped and self.state == "idle" and not self.last_error:
                self.message = "Nothing was running."

    def finished_feed(self, player, status):
        snap = player.snapshot()
        return {"paused": False, "index": snap["index"], "total": player.total,
                "scenario": player.scenario, "loops": player.loops,
                "finished": True, "status": status}

    def play_done(self, player, completed, error):
        if error:
            status = "Replay failed"
        else:
            status = "Replay finished" if completed else "Replay stopped"
        feed = self.finished_feed(player, status)
        with self._lock:
            if self.player is not player:
                return
            if error:
                self.last_error = error
                self.message = "Replay failed: " + error
            else:
                self.message = status + "."
            self.last_feed = feed
            self.player = None
            self.state = "idle"

    def status(self):
        geom = screen_geometry()
        with self._lock:
            state, message, last_error = self.state, self.message, self.last_error
            player, scenario = self.player, self.last_scenario
            paused = False
            if state in ("recording", "stopping"):
                count, duration = self.recorder.stats()
                index, total = count, w.RECORD_MAX_EVENTS
            elif state == "playing" and player is not None:
                snap = player.snapshot()
                paused = snap["paused"]
                count = player.total
                if player.action_delay > 0:
                    loop_ms = (max(0, len(player.scenario["events"]) - 1) *
                               player.action_delay * 1000 / player.speed)
                else:
                    loop_ms = float(player.scenario.get("duration_ms", 0)) / player.speed
                duration = loop_ms * player.loops + max(0, player.loops - 1) * LOOP_GAP_S * 1000
                index, total = snap["index"], max(1, player.total)
            else:
                count = len(scenario["events"]) if scenario else 0
                duration = float(scenario.get("duration_ms", 0)) if scenario else 0.0
                index = total = 0
            result = {"state": state, "message": message, "last_error": last_error,
                      "events": count, "duration_ms": duration, "index": index,
                      "total": total, "paused": paused, "revision": self.revision,
                      "hook_ok": self.hook_ok, "hook_error": self.hook.error,
                      "screen": geom, "record_limit_ms": w.RECORD_MAX_MS}
        return result

    def replay_feed(self):
        with self._lock:
            player = self.player
            if self.state == "playing" and player is not None:
                snap = player.snapshot()
                return {"paused": snap["paused"], "index": snap["index"],
                        "total": player.total, "scenario": player.scenario,
                        "loops": player.loops, "finished": False, "status": "Replaying"}
            return self.last_feed

    def set_mouse_sample_interval_ms(self, value):
        return self.recorder.set_mouse_sample_interval_ms(value)

    def mouse_sample_interval_ms(self):
        return self.recorder.sample_interval_ms()

    def shutdown(self):
        with self._lock:
            if self.closed:
                return
            self.closed = True
            player = self.player
        self.stop_all()
        if player is not None:
            player.join(timeout=2)
        self.controls.put(None)
        self.worker.join(timeout=2)
        self.hook.stop()


_engine = None
_engine_lock = threading.Lock()


def get_engine():
    global _engine
    with _engine_lock:
        if _engine is None:
            _engine = Engine()
        return _engine
