"""Replay thread: turns recorded events back into Win32 input."""

import threading
import time

import record as w
from record import screen_geometry

LOOP_GAP_S = 0.2
XBUTTON_DATA = {"x1": 1 << 16, "x2": 2 << 16}
MOVE_FLAGS = w.MOUSEEVENTF_MOVE | w.MOUSEEVENTF_ABSOLUTE | w.MOUSEEVENTF_VIRTUALDESK


def send(items):
    """Send one batch; fail loudly if Windows blocks it (UIPI, locked desktop)."""
    sent = w.send_inputs(items)
    if sent != len(items):
        raise OSError("SendInput inserted " + str(sent) + "/" + str(len(items)) + " events")


def key_flags(scan, extended, action):
    flags = w.KEYEVENTF_KEYUP if action == "up" else 0
    if scan:
        flags |= w.KEYEVENTF_SCANCODE
    if extended:
        flags |= w.KEYEVENTF_EXTENDEDKEY
    return flags


def key_input(vk, scan, extended, action):
    return w.key_input(0 if scan else vk, scan, key_flags(scan, extended, action))


def button_input(button, action, dx=0, dy=0, extra=0):
    flags = (w.BUTTON_DOWN if action == "down" else w.BUTTON_UP)[button]
    return w.mouse_input(dx, dy, XBUTTON_DATA.get(button, 0), extra | flags)


class Player(threading.Thread):
    """One replay thread. Input state is only touched while holding _lock."""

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
