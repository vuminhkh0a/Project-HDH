"""Replay engine: control queue, recording/playback state and status."""

import atexit
import queue
import threading
from pathlib import Path

import record as w
from record import HookThread, Recorder, ScenarioStore, screen_geometry
from player import LOOP_GAP_S, Player

PROJECT_ROOT = Path(__file__).resolve().parent


def human_ms(ms):
    seconds = max(0.0, float(ms)) / 1000.0
    if seconds < 60:
        return str(round(seconds, 2)) + " s"
    return str(int(seconds // 60)) + "m " + str(round(seconds % 60, 1)) + "s"


class Engine:
    def __init__(self, root=None):
        self.store = ScenarioStore(root or PROJECT_ROOT)
        self.recorder = Recorder()
        self.state, self.message, self.last_error = "idle", "", ""
        self.last_scenario = self.last_feed = self.player = None
        self.revision, self.limit_notified, self.closed = 0, False, False
        self.controls = queue.Queue()
        self._lock = threading.RLock()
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
