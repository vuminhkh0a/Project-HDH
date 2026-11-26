"""Person 2 - replay thread and the application engine/state machine."""

from __future__ import annotations

import atexit
import itertools
import queue
import threading
import time
from pathlib import Path

import record as w
from record import (HOTKEYS, AuditLog, HookThread, Recorder, ScenarioStore,
                    screen_geometry)

PROJECT_ROOT = Path(__file__).resolve().parent

_BUTTON = {
    ("left", "down"): (w.MOUSEEVENTF_LEFTDOWN, 0),
    ("left", "up"): (w.MOUSEEVENTF_LEFTUP, 0),
    ("right", "down"): (w.MOUSEEVENTF_RIGHTDOWN, 0),
    ("right", "up"): (w.MOUSEEVENTF_RIGHTUP, 0),
    ("middle", "down"): (w.MOUSEEVENTF_MIDDLEDOWN, 0),
    ("middle", "up"): (w.MOUSEEVENTF_MIDDLEUP, 0),
    ("x1", "down"): (w.MOUSEEVENTF_XDOWN, 1 << 16),
    ("x1", "up"): (w.MOUSEEVENTF_XUP, 1 << 16),
    ("x2", "down"): (w.MOUSEEVENTF_XDOWN, 2 << 16),
    ("x2", "up"): (w.MOUSEEVENTF_XUP, 2 << 16),
}
LOOP_GAP_S = 0.2


def human_ms(ms: float) -> str:
    seconds = max(0.0, float(ms)) / 1000.0
    if seconds < 60:
        return f"{seconds:.2f} s"
    minutes, seconds = divmod(seconds, 60)
    return f"{int(minutes)}m {seconds:04.1f}s"


class Player(threading.Thread):
    """One replay run; supports pause/resume, loops and speed."""

    def __init__(self, scenario: dict, start_delay: float, on_done,
                 loops: int = 1, speed: float = 1.0,
                 action_delay: float = 0.0) -> None:
        super().__init__(name="replay", daemon=True)
        self.scenario = scenario
        self.start_delay = max(0.0, float(start_delay))
        self.loops = max(1, int(loops))
        self.speed = min(10.0, max(0.1, float(speed)))
        self.action_delay = min(60.0, max(0.0, float(action_delay)))
        self.on_done = on_done
        self.total = len(scenario.get("events", [])) * self.loops
        self.index = 0
        self.error = ""
        self.completed = False
        self._stop = threading.Event()
        self._pause = threading.Event()
        self._lock = threading.RLock()
        self._pressed_keys: dict[tuple[int, int, bool], None] = {}
        self._pressed_buttons: dict[str, None] = {}
        self._paused_keys: dict[tuple[int, int, bool], None] = {}
        self._paused_buttons: dict[str, None] = {}
        self._target_geom = screen_geometry()
        self._source_geom = scenario.get("screen") or self._target_geom

    @property
    def paused(self) -> bool:
        return self._pause.is_set()

    def stop(self) -> None:
        with self._lock:
            self._stop.set()
            self._pause.clear()
            self._paused_keys.clear()
            self._paused_buttons.clear()
            self._release_all()

    def pause(self) -> None:
        with self._lock:
            if self._stop.is_set() or self._pause.is_set():
                return
            self._pause.set()
            self._paused_keys = dict(self._pressed_keys)
            self._paused_buttons = dict(self._pressed_buttons)
            self._release_all()

    def resume(self) -> None:
        with self._lock:
            if not self._pause.is_set() or self._stop.is_set():
                return
            try:
                for vk, scan, extended in self._paused_keys:
                    flags = w.KEYEVENTF_SCANCODE if scan else 0
                    if extended:
                        flags |= w.KEYEVENTF_EXTENDEDKEY
                    w.send_inputs([w.key_input(0 if scan else vk, scan, flags)])
                    self._pressed_keys.setdefault((vk, scan, extended), None)
                for button in self._paused_buttons:
                    flag, data = _BUTTON[(button, "down")]
                    w.send_inputs([w.mouse_input(0, 0, data, flag)])
                    self._pressed_buttons.setdefault(button, None)
            finally:
                self._paused_keys.clear()
                self._paused_buttons.clear()
                self._pause.clear()

    def run(self) -> None:
        try:
            self._play()
        except Exception as exc:
            self.error = str(exc) or exc.__class__.__name__
        finally:
            with self._lock:
                self._release_all()
            stopped = self._stop.is_set()
            try:
                self.on_done(self, stopped, self.completed, self.error)
            except Exception:
                pass

    def _play(self) -> None:
        if self.start_delay and not self._wait_until(time.perf_counter() + self.start_delay):
            return
        events = self.scenario["events"]
        for loop in range(self.loops):
            started = time.perf_counter()
            for index, event in enumerate(events):
                # "delay" is stored per event; absolute "t" avoids drift.
                if self.action_delay > 0:
                    target = started + index * self.action_delay / self.speed
                else:
                    target = started + float(event["t"]) / 1000.0 / self.speed
                while True:
                    if not self._wait_until(target):
                        return
                    with self._lock:
                        if self._stop.is_set():
                            return
                        if not self._pause.is_set():
                            self._inject(event)
                            break
                self.index = loop * len(events) + index + 1
            with self._lock:
                if self._stop.is_set():
                    return
                self._release_all()
            if loop < self.loops - 1:
                if not self._wait_until(time.perf_counter() + LOOP_GAP_S):
                    return
        self.completed = True

    def _wait_until(self, target: float) -> bool:
        while True:
            if self._stop.is_set():
                return False
            if self._pause.is_set():
                paused_at = time.perf_counter()
                while self._pause.is_set():
                    if self._stop.is_set():
                        return False
                    time.sleep(0.02)
                target += time.perf_counter() - paused_at
                continue
            remaining = target - time.perf_counter()
            if remaining <= 0:
                if self._pause.is_set():
                    continue
                return True
            time.sleep(min(remaining, 0.02))

    def _inject(self, event: dict) -> None:
        if event["type"] == "key":
            self._inject_key(event)
        else:
            self._inject_mouse(event)

    def _inject_key(self, event: dict) -> None:
        vk, scan = int(event.get("vk", 0)), int(event.get("scan", 0))
        extended = bool(event.get("extended", False))
        flags = w.KEYEVENTF_SCANCODE if scan else 0
        if extended:
            flags |= w.KEYEVENTF_EXTENDEDKEY
        if event["action"] == "up":
            flags |= w.KEYEVENTF_KEYUP
        w.send_inputs([w.key_input(0 if scan else vk, scan, flags)])
        key = (vk, scan, extended)
        if event["action"] == "down":
            self._pressed_keys.setdefault(key, None)
        else:
            self._pressed_keys.pop(key, None)

    def _inject_mouse(self, event: dict) -> None:
        x, y = w.scale_point(int(event["x"]), int(event["y"]),
                             self._source_geom, self._target_geom)
        dx, dy = w.normalize_point(x, y, self._target_geom)
        base = w.MOUSEEVENTF_MOVE | w.MOUSEEVENTF_ABSOLUTE | w.MOUSEEVENTF_VIRTUALDESK
        action = event["action"]
        if action == "move":
            w.send_inputs([w.mouse_input(dx, dy, 0, base)])
        elif action == "wheel":
            delta = int(event.get("delta", 0)) & 0xFFFF
            w.send_inputs([w.mouse_input(dx, dy, delta << 16, base | w.MOUSEEVENTF_WHEEL)])
        else:
            flag, data = _BUTTON[(event["button"], action)]
            w.send_inputs([w.mouse_input(dx, dy, data, base | flag)])
            if action == "down":
                self._pressed_buttons.setdefault(event["button"], None)
            else:
                self._pressed_buttons.pop(event["button"], None)

    def _release_all(self) -> None:
        for vk, scan, extended in reversed(self._pressed_keys):
            flags = w.KEYEVENTF_KEYUP | (w.KEYEVENTF_SCANCODE if scan else 0)
            if extended:
                flags |= w.KEYEVENTF_EXTENDEDKEY
            try:
                w.send_inputs([w.key_input(0 if scan else vk, scan, flags)])
            except OSError:
                pass
        self._pressed_keys.clear()
        for button in reversed(self._pressed_buttons):
            flag, data = _BUTTON[(button, "up")]
            try:
                w.send_inputs([w.mouse_input(0, 0, data, flag)])
            except OSError:
                pass
        self._pressed_buttons.clear()


class Engine:
    def __init__(self, root: Path | None = None) -> None:
        w.enable_dpi_awareness()
        base = root or PROJECT_ROOT
        self.store = ScenarioStore(base)
        try:
            self.store.normalize_names()
        except OSError:
            pass
        self.audit = AuditLog(self.store.dir)
        self.recorder = Recorder()
        self._lock = threading.RLock()
        self.state = "idle"
        self.message = "Starting..."
        self.last_error = ""
        self.last_scenario: dict | None = None
        self.revision = 0
        self.last_feed: dict | None = None
        self._player: Player | None = None
        self._limit_notified = False
        self._closed = False
        self._controls: queue.PriorityQueue = queue.PriorityQueue()
        self._control_seq = itertools.count()
        self._worker = threading.Thread(target=self._control_loop,
                                        name="engine-control", daemon=True)
        self._worker.start()
        self._hook = HookThread(self._on_key, self._on_mouse, self._on_hotkey,
                                hotkeys=HOTKEYS)
        self._hook.start()
        self._hook.ready.wait(2.0)
        self.hook_error = self._hook.error or (
            "" if self._hook.ready.is_set() else "hook thread did not start")
        self.hook_ok = not self.hook_error
        if self.hook_ok:
            self.message = "Ready."
        else:
            self.message = f"Input hooks unavailable: {self.hook_error}"
        self.audit.write(f"engine start hooks={'ok' if self.hook_ok else self.hook_error}")
        atexit.register(self.shutdown)

    def _on_key(self, vk: int, scan: int, extended: bool, down: bool) -> None:
        if self.state == "recording":
            self.recorder.add_key(vk, scan, extended, down)
            self._maybe_limit()

    def _on_mouse(self, action: str, x: int, y: int,
                  button: str | None = None, delta: int = 0) -> None:
        if self.state == "recording":
            self.recorder.add_mouse(action, x, y, button, delta)
            self._maybe_limit()

    def _maybe_limit(self) -> None:
        if self.recorder.limit_reached and not self._limit_notified:
            self._limit_notified = True
            self._controls.put((0, next(self._control_seq), "stop_record"))

    def _on_hotkey(self, action: str) -> None:
        priority = {"stop": 0, "pause": 1, "play": 2, "toggle_record": 3}.get(action, 9)
        self._controls.put((priority, next(self._control_seq), action))

    def _control_loop(self) -> None:
        while True:
            item = self._controls.get()
            if item is None:
                return
            action = item[2]
            if action is None:
                return
            try:
                if action == "toggle_record":
                    if self.state == "recording":
                        ok, message = self.stop_recording()
                    else:
                        ok, message = self.start_recording()
                    if not ok:
                        self._note(message)
                elif action == "play":
                    ok, message = self.play_last()
                    if not ok:
                        self._note(message)
                elif action == "pause":
                    ok, message = self.toggle_pause()
                    if not ok:
                        self._note(message)
                elif action == "stop":
                    self.stop_all()
                elif action == "stop_record" and self.state == "recording":
                    self.stop_recording()
            except Exception as exc:
                with self._lock:
                    self.last_error = f"Control action failed: {exc}"
                    self.message = self.last_error

    def _note(self, message: str) -> None:
        with self._lock:
            self.message = message

    def start_recording(self) -> tuple[bool, str]:
        with self._lock:
            if not self.hook_ok:
                return False, f"Input hooks unavailable: {self.hook_error}"
            if self.state != "idle":
                return False, f"Cannot start recording while {self.state}."
            self.recorder.start()
            self._limit_notified = False
            self.state = "recording"
            self.last_error = ""
            self.message = "Recording..."
            self.audit.write("record start")
            return True, self.message

    def stop_recording(self) -> tuple[bool, str]:
        with self._lock:
            if self.state != "recording":
                return False, "Not recording."
            self.state = "stopping"
        scenario = self.recorder.stop(self.store.new_name(), screen_geometry())
        if not scenario["events"]:
            with self._lock:
                self.state = "idle"
                self.message = "Recording stopped: no events were captured."
            self.audit.write("record stop empty")
            return True, self.message
        with self._lock:
            self.state = "idle"
            self.last_scenario = scenario
            self.last_error = ""
            self.message = (f"Saving {len(scenario['events'])} events "
                            f"({human_ms(scenario['duration_ms'])})...")
        error = ""
        path = None
        try:
            path = self.store.save(scenario)
        except Exception as exc:
            error = str(exc)
        with self._lock:
            self.revision += 1
            if error:
                self.last_error = f"Save failed: {error}"
                self.message = (f"{len(scenario['events'])} events kept in memory, "
                                f"but saving failed: {error}")
            else:
                self.message = (f"Saved {path.name}: {len(scenario['events'])} events, "
                                f"{human_ms(scenario['duration_ms'])}.")
            self.audit.write(f"record stop file={path.name if path else 'error'}")
            return True, self.message

    @staticmethod
    def _finished_feed(player: Player, status: str) -> dict:
        return {
            "paused": False,
            "index": player.index,
            "total": player.total,
            "scenario": player.scenario,
            "loops": player.loops,
            "finished": True,
            "status": status,
        }

    def play(self, scenario: dict, start_delay: float = 3.0,
             loops: int = 1, speed: float = 1.0,
             action_delay: float = 0.0) -> tuple[bool, str]:
        with self._lock:
            if self.state != "idle":
                return False, f"Cannot replay while {self.state}."
            events = scenario.get("events") if scenario else None
            if not events:
                return False, "Scenario has no events."
            loops = max(1, int(loops))
            speed = min(10.0, max(0.1, float(speed)))
            action_delay = min(60.0, max(0.0, float(action_delay)))
            player = Player(scenario, start_delay,
                            lambda p, s, c, e: self._on_play_done(p, s, c, e),
                            loops=loops, speed=speed, action_delay=action_delay)
            self.last_feed = None
            self._player = player
            self.state = "playing"
            self.last_error = ""
            wait = f" starting in {start_delay:g}s" if start_delay > 0 else ""
            loop_text = f" × {loops} loops" if loops > 1 else ""
            speed_text = f" at {speed:g}×" if speed != 1.0 else ""
            delay_text = (f", {action_delay:g}s between actions"
                          if action_delay > 0 else "")
            self.message = (f"Replaying {len(events)} events{loop_text}{speed_text}"
                            f"{delay_text}{wait}.")
            self.audit.write(
                f"replay start file={scenario.get('name', '?')} loops={loops} "
                f"speed={speed} delay={action_delay}")
        player.start()
        return True, self.message

    def toggle_pause(self) -> tuple[bool, str]:
        with self._lock:
            player = self._player if self.state == "playing" else None
        if player is None:
            return False, "Pause is available only while replaying."
        try:
            if player.paused:
                player.resume()
                message = "Replay resumed."
                self.audit.write("replay resume")
            else:
                player.pause()
                message = "Replay paused."
                self.audit.write("replay pause")
        except OSError as exc:
            return False, f"Could not change pause state: {exc}"
        with self._lock:
            self.message = message
        return True, message

    def play_last(self) -> tuple[bool, str]:
        with self._lock:
            if self.state != "idle":
                return False, f"Cannot replay while {self.state}."
            scenario = self.last_scenario
        if scenario is None:
            try:
                scenario = self.store.latest()
            except Exception as exc:
                return False, f"Could not read records: {exc}"
        if scenario is None:
            return False, "Nothing recorded yet."
        return self.play(scenario, start_delay=1.5)

    def stop_playback(self) -> bool:
        with self._lock:
            player = self._player
        if player is None:
            return False
        player.stop()
        player.join(timeout=3)
        with self._lock:
            if self._player is player:
                self.last_feed = self._finished_feed(player, "Replay stopped")
                self._player = None
                self.state = "idle"
                self.message = "Replay stopped. Any held keys/buttons were released."
                self.audit.write(f"replay end status=Replay stopped "
                                 f"actions={player.index}/{player.total}")
        return True

    def stop_all(self) -> None:
        stopped_player = self.stop_playback()
        stopped_record = False
        if self.state == "recording":
            stopped_record, _ = self.stop_recording()
        elif self.state == "stopping":
            stopped_record = True
        if not stopped_player and not stopped_record:
            with self._lock:
                self.message = "Emergency stop: nothing was running."

    def _on_play_done(self, player: Player, stopped: bool,
                      completed: bool, error: str) -> None:
        with self._lock:
            if self._player is not player:
                return
            if error:
                status = "Replay aborted"
            elif completed:
                status = "Replay finished"
            elif stopped:
                status = "Replay stopped"
            else:
                status = "Replay ended"
            self.last_feed = self._finished_feed(player, status)
            self._player = None
            self.state = "idle"
            self.audit.write(f"replay end status={status} "
                             f"actions={player.index}/{player.total}")
            if error:
                self.last_error = error
                self.message = f"Replay aborted: {error}"
            elif completed:
                self.message = f"Replay finished ({player.total} events)."
            elif stopped:
                self.message = "Replay stopped. Any held keys/buttons were released."
            else:
                self.message = "Replay ended."

    def status(self) -> dict:
        with self._lock:
            state, message = self.state, self.message
            last_error = self.last_error
            last_scenario = self.last_scenario
            player = self._player
            revision = self.revision
        paused = bool(player and player.paused)
        if state in ("recording", "stopping"):
            count = self.recorder.count()
            duration = self.recorder.elapsed_ms() if state == "recording" else 0.0
            index = count
            total = w.RECORD_MAX_EVENTS
        elif state == "playing" and player:
            count = player.total
            event_count = len(player.scenario.get("events", []))
            if player.action_delay > 0:
                loop_ms = max(0, event_count - 1) * player.action_delay * 1000 / player.speed
            else:
                loop_ms = float(player.scenario.get("duration_ms", 0)) / player.speed
            duration = (loop_ms * player.loops
                        + max(0, player.loops - 1) * LOOP_GAP_S * 1000)
            index = player.index
            total = max(1, player.total)
        else:
            count = len(last_scenario["events"]) if last_scenario else 0
            duration = float(last_scenario.get("duration_ms", 0)) if last_scenario else 0.0
            index = total = 0
        return {
            "state": state,
            "message": message,
            "last_error": last_error,
            "events": count,
            "duration_ms": duration,
            "index": index,
            "total": total,
            "paused": paused,
            "revision": revision,
            "hook_ok": self.hook_ok,
            "hook_error": self.hook_error,
            "screen": screen_geometry(),
            "record_limit_ms": w.RECORD_MAX_MS,
        }

    def set_mouse_sample_interval_ms(self, value: int) -> int:
        value = self.recorder.set_mouse_sample_interval_ms(value)
        self.audit.write(f"mouse sample interval={value}ms")
        return value

    def mouse_sample_interval_ms(self) -> int:
        return self.recorder.mouse_sample_interval_ms()

    def replay_feed(self) -> dict | None:
        with self._lock:
            if self.state == "playing" and self._player is not None:
                player = self._player
                return {
                    "paused": player.paused,
                    "index": player.index,
                    "total": player.total,
                    "scenario": player.scenario,
                    "loops": player.loops,
                    "finished": False,
                    "status": "Paused" if player.paused else "Replaying",
                }
            return self.last_feed

    def shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.stop_all()
        except Exception:
            pass
        try:
            self._hook.stop()
        except Exception:
            pass
        self.audit.write("engine stop")
        self.audit.close()
        self._controls.put((999, 0, None))


_engine: Engine | None = None
_engine_lock = threading.Lock()


def get_engine() -> Engine:
    global _engine
    with _engine_lock:
        if _engine is None:
            _engine = Engine()
        return _engine
