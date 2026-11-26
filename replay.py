"""Replay and engine control."""

import atexit
import queue
import threading
import time
from pathlib import Path

import record as w
from record import HOTKEYS, HookThread, Recorder, ScenarioStore, screen_geometry

PROJECT_ROOT = Path(__file__).resolve().parent
LOOP_GAP_S = 0.2

BUTTONS = {
    ("left", "down"): w.MOUSEEVENTF_LEFTDOWN,
    ("left", "up"): w.MOUSEEVENTF_LEFTUP,
    ("right", "down"): w.MOUSEEVENTF_RIGHTDOWN,
    ("right", "up"): w.MOUSEEVENTF_RIGHTUP,
    ("middle", "down"): w.MOUSEEVENTF_MIDDLEDOWN,
    ("middle", "up"): w.MOUSEEVENTF_MIDDLEUP,
    ("x1", "down"): w.MOUSEEVENTF_XDOWN,
    ("x1", "up"): w.MOUSEEVENTF_XUP,
    ("x2", "down"): w.MOUSEEVENTF_XDOWN,
    ("x2", "up"): w.MOUSEEVENTF_XUP,
}


def human_ms(ms):
    seconds = max(0.0, float(ms)) / 1000.0
    if seconds < 60:
        return str(round(seconds, 2)) + " s"
    minutes = int(seconds // 60)
    return str(minutes) + "m " + str(round(seconds % 60, 1)) + "s"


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
        self.total = len(scenario.get("events", [])) * self.loops
        self.index = 0
        self.completed = False
        self.error = ""
        self._stop = threading.Event()
        self._pause = threading.Event()
        self._lock = threading.RLock()
        self._pressed_keys = {}
        self._pressed_buttons = {}
        self._paused_keys = {}
        self._paused_buttons = {}
        self.target_geom = screen_geometry()
        self.source_geom = scenario.get("screen") or self.target_geom

    def paused(self):
        return self._pause.is_set()

    def stop(self):
        self._lock.acquire()
        self._stop.set()
        self._pause.clear()
        self._paused_keys.clear()
        self._paused_buttons.clear()
        self.release_all()
        self._lock.release()

    def pause(self):
        self._lock.acquire()
        if self._stop.is_set() or self._pause.is_set():
            self._lock.release()
            return
        self._pause.set()
        self._paused_keys = dict(self._pressed_keys)
        self._paused_buttons = dict(self._pressed_buttons)
        self.release_all()
        self._lock.release()

    def resume(self):
        self._lock.acquire()
        if not self._pause.is_set() or self._stop.is_set():
            self._lock.release()
            return
        for vk, scan, extended in self._paused_keys:
            flags = w.KEYEVENTF_SCANCODE if scan else 0
            if extended:
                flags = flags | w.KEYEVENTF_EXTENDEDKEY
            w.send_inputs([w.key_input(0 if scan else vk, scan, flags)])
            self._pressed_keys[(vk, scan, extended)] = None
        for button in self._paused_buttons:
            flags = BUTTONS[(button, "down")]
            data = 0
            if button == "x1":
                data = 1 << 16
            if button == "x2":
                data = 2 << 16
            w.send_inputs([w.mouse_input(0, 0, data, flags)])
            self._pressed_buttons[button] = None
        self._paused_keys.clear()
        self._paused_buttons.clear()
        self._pause.clear()
        self._lock.release()

    def run(self):
        self._play()
        self._lock.acquire()
        self.release_all()
        self._lock.release()
        self.on_done(self, self._stop.is_set(), self.completed, self.error)

    def _play(self):
        if self.start_delay > 0:
            if not self.wait_until(time.perf_counter() + self.start_delay):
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
                    self._lock.acquire()
                    if self._stop.is_set():
                        self._lock.release()
                        return
                    if not self._pause.is_set():
                        if event["type"] == "key":
                            self.inject_key(event)
                        else:
                            self.inject_mouse(event)
                        self._lock.release()
                        break
                    self._lock.release()
                self.index = loop * len(events) + index + 1
            self._lock.acquire()
            if self._stop.is_set():
                self._lock.release()
                return
            self.release_all()
            self._lock.release()
            if loop < self.loops - 1:
                if not self.wait_until(time.perf_counter() + LOOP_GAP_S):
                    return
        self.completed = True

    def wait_until(self, target):
        while True:
            if self._stop.is_set():
                return False
            if self._pause.is_set():
                paused_at = time.perf_counter()
                while self._pause.is_set():
                    if self._stop.is_set():
                        return False
                    time.sleep(0.02)
                target = target + time.perf_counter() - paused_at
                continue
            remaining = target - time.perf_counter()
            if remaining <= 0:
                return True
            time.sleep(min(remaining, 0.02))

    def inject_key(self, event):
        vk = int(event.get("vk", 0))
        scan = int(event.get("scan", 0))
        extended = bool(event.get("extended", False))
        flags = w.KEYEVENTF_SCANCODE if scan else 0
        if extended:
            flags = flags | w.KEYEVENTF_EXTENDEDKEY
        if event["action"] == "up":
            flags = flags | w.KEYEVENTF_KEYUP
        w.send_inputs([w.key_input(0 if scan else vk, scan, flags)])
        key = (vk, scan, extended)
        if event["action"] == "down":
            self._pressed_keys[key] = None
        else:
            self._pressed_keys.pop(key, None)

    def inject_mouse(self, event):
        x, y = w.scale_point(int(event["x"]), int(event["y"]),
                             self.source_geom, self.target_geom)
        dx, dy = w.normalize_point(x, y, self.target_geom)
        flags = w.MOUSEEVENTF_MOVE | w.MOUSEEVENTF_ABSOLUTE | w.MOUSEEVENTF_VIRTUALDESK
        action = event["action"]
        if action == "move":
            w.send_inputs([w.mouse_input(dx, dy, 0, flags)])
        elif action == "wheel":
            data = (int(event.get("delta", 0)) & 65535) << 16
            w.send_inputs([w.mouse_input(dx, dy, data, flags | w.MOUSEEVENTF_WHEEL)])
        else:
            button = event["button"]
            data = 0
            if button == "x1":
                data = 1 << 16
            if button == "x2":
                data = 2 << 16
            w.send_inputs([w.mouse_input(dx, dy, data, flags | BUTTONS[(button, action)])])
            if action == "down":
                self._pressed_buttons[button] = None
            else:
                self._pressed_buttons.pop(button, None)

    def release_all(self):
        for vk, scan, extended in reversed(list(self._pressed_keys)):
            flags = w.KEYEVENTF_KEYUP
            if scan:
                flags = flags | w.KEYEVENTF_SCANCODE
            if extended:
                flags = flags | w.KEYEVENTF_EXTENDEDKEY
            w.send_inputs([w.key_input(0 if scan else vk, scan, flags)])
        self._pressed_keys.clear()
        for button in reversed(list(self._pressed_buttons)):
            data = 0
            if button == "x1":
                data = 1 << 16
            if button == "x2":
                data = 2 << 16
            w.send_inputs([w.mouse_input(0, 0, data, BUTTONS[(button, "up")])])
        self._pressed_buttons.clear()


class Engine:
    def __init__(self, root=None):
        self.store = ScenarioStore(root or PROJECT_ROOT)
        self.recorder = Recorder()
        self.state = "idle"
        self.message = "Ready."
        self.last_error = ""
        self.last_scenario = None
        self.revision = 0
        self.last_feed = None
        self.player = None
        self.limit_notified = False
        self.closed = False
        self.controls = queue.Queue()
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
        while True:
            action = self.controls.get()
            if action is None:
                return
            if action == "toggle_record":
                if self.state == "recording":
                    ok, message = self.stop_recording()
                else:
                    ok, message = self.start_recording()
                if not ok:
                    self.message = message
            if action == "play":
                ok, message = self.play_last()
                if not ok:
                    self.message = message
            if action == "pause":
                ok, message = self.toggle_pause()
                if not ok:
                    self.message = message
            if action == "stop":
                self.stop_all()
            if action == "stop_record" and self.state == "recording":
                self.stop_recording()

    def start_recording(self):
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
        if self.state != "recording":
            return False, "Not recording."
        self.state = "stopping"
        scenario = self.recorder.stop("", screen_geometry())
        if not scenario["events"]:
            self.state = "idle"
            self.message = "Recording stopped: no events."
            return True, self.message
        path = self.store.save(scenario)
        self.state = "idle"
        self.last_scenario = scenario
        self.revision = self.revision + 1
        self.message = "Saved " + path.name + ": " + str(len(scenario["events"])) + " events."
        return True, self.message

    def play(self, scenario, start_delay=0, loops=1, speed=1.0, action_delay=0.0):
        if self.state != "idle":
            return False, "Cannot replay while " + self.state + "."
        if not scenario.get("events"):
            return False, "Scenario has no events."
        loops = max(1, int(loops))
        speed = min(10.0, max(0.1, float(speed)))
        action_delay = min(60.0, max(0.0, float(action_delay)))
        self.player = Player(scenario, start_delay, self.play_done,
                             loops, speed, action_delay)
        self.last_feed = None
        self.state = "playing"
        self.last_error = ""
        self.message = "Replaying."
        self.player.start()
        return True, self.message

    def play_last(self):
        if self.state != "idle":
            return False, "Cannot replay while " + self.state + "."
        if self.last_scenario is None:
            files = sorted(self.store.dir.glob("*.json"),
                           key=lambda p: p.stat().st_mtime, reverse=True)
            if files:
                self.last_scenario = self.store.load(files[0].stem)
        if self.last_scenario is None:
            return False, "Nothing recorded yet."
        return self.play(self.last_scenario, 1.5)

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
        player.stop()
        player.join(timeout=3)
        if self.player is player:
            self.last_feed = self.finished_feed(player, "Replay stopped")
            self.player = None
            self.state = "idle"
            self.message = "Replay stopped."
        return True

    def stop_all(self):
        stopped_player = self.stop_playback()
        stopped_record = False
        if self.state == "recording":
            stopped_record = self.stop_recording()[0]
        if not stopped_player and not stopped_record:
            self.message = "Nothing was running."

    def finished_feed(self, player, status):
        return {"paused": False, "index": player.index, "total": player.total,
                "scenario": player.scenario, "loops": player.loops,
                "finished": True, "status": status}

    def play_done(self, player, stopped, completed, error):
        if self.player is not player:
            return
        if completed:
            status = "Replay finished"
        else:
            status = "Replay stopped"
        self.last_feed = self.finished_feed(player, status)
        self.player = None
        self.state = "idle"
        if completed:
            self.message = "Replay finished."
        else:
            self.message = "Replay stopped."

    def status(self):
        player = self.player
        paused = player is not None and player.paused()
        if self.state in ("recording", "stopping"):
            count = len(self.recorder.events)
            if self.state == "recording":
                duration = (time.perf_counter() - self.recorder.t0) * 1000
            else:
                duration = 0.0
            index = count
            total = w.RECORD_MAX_EVENTS
        elif self.state == "playing" and player is not None:
            count = player.total
            if player.action_delay > 0:
                loop_ms = max(0, len(player.scenario["events"]) - 1) * player.action_delay * 1000 / player.speed
            else:
                loop_ms = float(player.scenario.get("duration_ms", 0)) / player.speed
            duration = loop_ms * player.loops + max(0, player.loops - 1) * LOOP_GAP_S * 1000
            index = player.index
            total = max(1, player.total)
        else:
            count = len(self.last_scenario["events"]) if self.last_scenario else 0
            duration = float(self.last_scenario.get("duration_ms", 0)) if self.last_scenario else 0.0
            index = 0
            total = 0
        return {"state": self.state, "message": self.message,
                "last_error": self.last_error, "events": count,
                "duration_ms": duration, "index": index, "total": total,
                "paused": paused, "revision": self.revision,
                "hook_ok": self.hook_ok, "hook_error": self.hook.error,
                "screen": screen_geometry(), "record_limit_ms": w.RECORD_MAX_MS}

    def replay_feed(self):
        player = self.player
        if self.state == "playing" and player is not None:
            return {"paused": player.paused(), "index": player.index,
                    "total": player.total, "scenario": player.scenario,
                    "loops": player.loops, "finished": False,
                    "status": "Replaying"}
        return self.last_feed

    def set_mouse_sample_interval_ms(self, value):
        return self.recorder.set_mouse_sample_interval_ms(value)

    def mouse_sample_interval_ms(self):
        return self.recorder.mouse_sample_ms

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
