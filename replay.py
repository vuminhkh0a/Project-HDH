"""Replay engine: Win32 input player, control queue and engine state.

Core OS concepts used in this file:
  - Threads (ch3-4): hooks, Player, control worker and Streamlit run concurrently.
  - Synchronization (ch6): `_lock` protects state transitions and input state.
  - Producer-consumer (ch7): handlers put commands into `controls`; worker consumes.
  - I/O systems (ch12): Win32 `SendInput` injects recorded keyboard/mouse events.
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
    """Format milliseconds as a short human-readable string."""
    seconds = max(0.0, float(ms)) / 1000.0
    if seconds < 60:
        return str(round(seconds, 2)) + " s"
    return str(int(seconds // 60)) + "m " + str(round(seconds % 60, 1)) + "s"


def send(items):
    """Inject a batch of input events; fail loudly if Windows blocks them."""
    sent = w.send_inputs(items)
    if sent != len(items):
        raise OSError("SendInput inserted " + str(sent) + "/" + str(len(items)) + " events")


def key_input(vk, scan, extended, action):
    """Build one KEYBDINPUT for a key down/up action."""
    flags = w.KEYEVENTF_KEYUP if action == "up" else 0
    if scan:
        flags |= w.KEYEVENTF_SCANCODE
    if extended:
        flags |= w.KEYEVENTF_EXTENDEDKEY
    return w.key_input(0 if scan else vk, scan, flags)


def button_input(button, action, dx=0, dy=0, extra=0):
    """Build one MOUSEINPUT for a mouse button down/up action."""
    flags = (w.BUTTON_DOWN if action == "down" else w.BUTTON_UP)[button]
    return w.mouse_input(dx, dy, XBUTTON_DATA.get(button, 0), extra | flags)


# ---------------------------------------------------------------------------
# Player: replay one recorded scenario on its own thread.
# ---------------------------------------------------------------------------

class Player(threading.Thread):
    """Inject recorded events back into Windows, honoring recorded delays."""

    def __init__(self, scenario, start_delay, on_done, loops=1, speed=1.0,
                 action_delay=0.0):
        threading.Thread.__init__(self, name="replay", daemon=True)
        self.scenario = scenario
        self.start_delay = max(0.0, float(start_delay))
        self.loops = max(1, int(loops))
        self.speed = min(10.0, max(0.1, float(speed)))
        self.action_delay = min(60.0, max(0.0, float(action_delay)))
        self.on_done = on_done
        self.total = len(scenario.get("events", [])) * self.loops
        self.index = 0
        self.completed = False
        self.error = ""
        # Do not name these _stop/_pause: Thread already uses those names.
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._lock = threading.RLock()
        self._pressed_keys = set()
        self._pressed_buttons = set()
        self._paused_keys = set()
        self._paused_buttons = set()
        self.target_geom = screen_geometry()
        self.source_geom = scenario.get("screen") or self.target_geom

    def paused(self):
        return self._pause_event.is_set()

    def stop(self):
        with self._lock:
            self._stop_event.set()
            self._pause_event.clear()
            self._paused_keys.clear()
            self._paused_buttons.clear()
            self.release_all()

    def pause(self):
        with self._lock:
            if self._stop_event.is_set() or self._pause_event.is_set():
                return
            self._pause_event.set()
            self._paused_keys = set(self._pressed_keys)
            self._paused_buttons = set(self._pressed_buttons)
            self.release_all()

    def resume(self):
        with self._lock:
            if not self._pause_event.is_set() or self._stop_event.is_set():
                return
            items = [key_input(vk, scan, ext, "down")
                     for vk, scan, ext in self._paused_keys]
            items += [button_input(button, "down") for button in self._paused_buttons]
            if items:
                send(items)
            self._pressed_keys.update(self._paused_keys)
            self._pressed_buttons.update(self._paused_buttons)
            self._paused_keys.clear()
            self._paused_buttons.clear()
            self._pause_event.clear()

    def run(self):
        # Always release held keys/buttons and report the result, even on error.
        try:
            self._play()
        except Exception as exc:
            self.error = str(exc) or exc.__class__.__name__
        finally:
            with self._lock:
                try:
                    self.release_all()
                except Exception as exc:
                    if not self.error:
                        self.error = str(exc)
                stopped = self._stop_event.is_set()
            self.on_done(self, stopped, self.completed and not self.error, self.error)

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
                while True:
                    if not self.wait_until(target):
                        return
                    with self._lock:
                        if self._stop_event.is_set():
                            return
                        if not self._pause_event.is_set():
                            self.inject(event)
                            break
                self.index = loop * len(events) + index + 1
            with self._lock:
                if self._stop_event.is_set():
                    return
                self.release_all()
            if loop < self.loops - 1 and not self.wait_until(time.perf_counter() + LOOP_GAP_S):
                return
        self.completed = True

    def wait_until(self, target):
        """Sleep until target time; pause shifts the target, stop cancels it."""
        while True:
            if self._stop_event.is_set():
                return False
            if self._pause_event.is_set():
                paused_at = time.perf_counter()
                while self._pause_event.is_set():
                    if self._stop_event.is_set():
                        return False
                    time.sleep(0.02)
                target += time.perf_counter() - paused_at
                continue
            remaining = target - time.perf_counter()
            if remaining <= 0:
                return True
            time.sleep(min(remaining, 0.02))

    def inject(self, event):
        """Translate one recorded event into a Win32 SendInput call."""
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
        """Release keys/buttons still held, so no key stays stuck after replay."""
        items = [key_input(vk, scan, ext, "up") for vk, scan, ext in self._pressed_keys]
        items += [button_input(button, "up") for button in self._pressed_buttons]
        self._pressed_keys.clear()
        self._pressed_buttons.clear()
        if items:
            send(items)


# ---------------------------------------------------------------------------
# Engine: owns state, hooks, recorder and the control queue.
# ---------------------------------------------------------------------------

class Engine:
    """Coordinates recording, replay and the Streamlit UI."""

    def __init__(self, root=None):
        self.store = ScenarioStore(root or PROJECT_ROOT)
        self.recorder = Recorder()
        self.state = "idle"
        self.message = ""
        self.last_error = ""
        self.last_scenario = None
        self.last_feed = None
        self.player = None
        self.revision = 0
        self.limit_notified = False
        self.closed = False
        self.controls = queue.Queue()  # producer-consumer buffer for UI/hotkeys
        self._lock = threading.RLock()  # critical section for state transitions
        self.worker = threading.Thread(target=self.control_loop, daemon=True)
        self.worker.start()
        self.hook = HookThread(self.on_key, self.on_mouse, self.on_hotkey)
        self.hook.start()
        self.hook.ready.wait(2.0)
        self.hook_ok = self.hook.error == "" and self.hook.ready.is_set()
        if not self.hook_ok:
            self.message = "Input hooks unavailable: " + self.hook.error
        atexit.register(self.shutdown)

    def on_key(self, vk, scan, extended, down):
        if self.state == "recording":
            self.recorder.add_key(vk, scan, extended, down)
            self.maybe_limit()

    def on_mouse(self, action, x, y, button=None, delta=0):
        if self.state == "recording":
            self.recorder.add_mouse(action, x, y, button, delta)
            self.maybe_limit()

    def maybe_limit(self):
        if self.recorder.limit_reached and not self.limit_notified:
            self.limit_notified = True
            self.controls.put("stop_record")

    def on_hotkey(self, action):
        self.controls.put(action)

    def control_loop(self):
        """Consume commands sent by hotkeys or the UI."""
        while True:
            action = self.controls.get()
            if action is None:
                return
            try:
                if action == "stop":
                    self.stop_all()
                elif action == "stop_record":
                    if self.state == "recording":
                        self._report(self.stop_recording())
                elif action == "toggle_record":
                    self._report(self.stop_recording() if self.state == "recording"
                                 else self.start_recording())
                elif action == "play":
                    self._report(self.play_last())
                elif action == "pause":
                    self._report(self.toggle_pause())
            except Exception as exc:
                self.last_error = "Control error: " + str(exc)
                self.message = self.last_error

    def _report(self, result):
        ok, message = result
        if not ok:
            self.message = message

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
        # Check-and-set under the lock: only one caller may stop the recorder.
        with self._lock:
            if self.state != "recording":
                return False, "Not recording."
            self.state = "stopping"
        scenario = None
        try:
            scenario = self.recorder.stop("", screen_geometry())
            path = self.store.save(scenario) if scenario["events"] else None
        except Exception as exc:
            with self._lock:
                self.state = "idle"
                self.last_scenario = scenario or self.last_scenario
                self.last_error = "Stop recording failed: " + str(exc)
                self.message = self.last_error
            return False, self.message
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
        with self._lock:
            if self.state != "idle":
                return False, "Cannot replay while " + self.state + "."
            self.player = Player(scenario, start_delay, self.play_done,
                                 loops, speed, action_delay)
            self.last_feed = None
            self.state = "playing"
            self.last_error = ""
            self.message = "Replaying."
            try:
                self.player.start()
            except Exception as exc:
                self.player = None
                self.state = "idle"
                self.last_error = "Cannot start replay: " + str(exc)
                self.message = self.last_error
                return False, self.message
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
        player = self.player
        if self.state != "playing" or player is None:
            return False, "Pause is available only while replaying."
        if player.paused():
            player.resume()
            self.message = "Replay resumed."
        else:
            player.pause()
            self.message = "Replay paused."
        return True, self.message

    def stop_playback(self):
        player = self.player
        if player is None:
            return False
        try:
            player.stop()
        except Exception as exc:
            self.last_error = str(exc)
        player.join(timeout=3)
        if player.is_alive():
            with self._lock:
                self.last_error = "Replay thread did not stop; try again."
                self.message = self.last_error
            return False
        with self._lock:
            if self.player is player:
                self.last_feed = self.finished_feed(player, "Replay stopped")
                self.player = None
                self.state = "idle"
                self.message = "Replay stopped."
        return True

    def stop_all(self):
        stopped = self.stop_playback()
        if self.state == "recording":
            stopped = self.stop_recording()[0] or stopped
        if not stopped and self.state == "idle" and not self.last_error:
            self.message = "Nothing was running."

    def finished_feed(self, player, status):
        return {"paused": False, "index": player.index, "total": player.total,
                "scenario": player.scenario, "loops": player.loops,
                "finished": True, "status": status}

    def play_done(self, player, stopped, completed, error):
        with self._lock:
            if self.player is not player:
                return
            if error:
                status = "Replay failed"
                self.last_error = error
                self.message = "Replay failed: " + error
            else:
                status = "Replay finished" if completed else "Replay stopped"
                self.message = status + "."
            self.last_feed = self.finished_feed(player, status)
            self.player = None
            self.state = "idle"

    def status(self):
        player, state = self.player, self.state
        paused = player is not None and player.paused()
        if state in ("recording", "stopping"):
            count, duration = self.recorder.stats()
            if state == "stopping":
                duration = 0.0
            index, total = count, w.RECORD_MAX_EVENTS
        elif state == "playing" and player is not None:
            count = player.total
            if player.action_delay > 0:
                loop_ms = (max(0, len(player.scenario["events"]) - 1) *
                           player.action_delay * 1000 / player.speed)
            else:
                loop_ms = float(player.scenario.get("duration_ms", 0)) / player.speed
            duration = loop_ms * player.loops + max(0, player.loops - 1) * LOOP_GAP_S * 1000
            index, total = player.index, max(1, player.total)
        else:
            scenario = self.last_scenario
            count = len(scenario["events"]) if scenario else 0
            duration = float(scenario.get("duration_ms", 0)) if scenario else 0.0
            index = total = 0
        return {"state": state, "message": self.message, "last_error": self.last_error,
                "events": count, "duration_ms": duration, "index": index,
                "total": total, "paused": paused, "revision": self.revision,
                "hook_ok": self.hook_ok, "hook_error": self.hook.error,
                "screen": screen_geometry(), "record_limit_ms": w.RECORD_MAX_MS}

    def replay_feed(self):
        player = self.player
        if self.state == "playing" and player is not None:
            return {"paused": player.paused(), "index": player.index,
                    "total": player.total, "scenario": player.scenario,
                    "loops": player.loops, "finished": False, "status": "Replaying"}
        return self.last_feed

    def set_mouse_sample_interval_ms(self, value):
        return self.recorder.set_mouse_sample_interval_ms(value)

    def mouse_sample_interval_ms(self):
        return self.recorder.sample_interval_ms()

    def shutdown(self):
        if self.closed:
            return
        self.closed = True
        self.stop_all()
        self.hook.stop()
        self.controls.put(None)


_engine = None


def get_engine():
    global _engine
    if _engine is None:
        _engine = Engine()
    return _engine
