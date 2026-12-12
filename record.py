"""Win32 low-level hooks, recording and JSON scenario storage."""

import ctypes
import json
import os
import re
import threading
import time
from ctypes import wintypes
from datetime import datetime
from pathlib import Path

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

ULONG_PTR = wintypes.WPARAM
LRESULT = ctypes.c_ssize_t
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

HOTKEYS = {0x76: "pause", 0x77: "toggle_record", 0x78: "play", 0x79: "stop"}
KEY_LABELS = {"pause": "F7", "toggle_record": "F8", "play": "F9", "stop": "F10"}

WH_KEYBOARD_LL, WH_MOUSE_LL = 13, 14
WM_QUIT, PM_NOREMOVE = 0x0012, 0
WM_KEYDOWN, WM_KEYUP = 0x0100, 0x0101
WM_SYSKEYDOWN, WM_SYSKEYUP = 0x0104, 0x0105
LLKHF_EXTENDED, LLKHF_INJECTED, LLMHF_INJECTED = 0x01, 0x10, 0x01
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_SCANCODE = 0x0001, 0x0002, 0x0008
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0201, 0x0202
WM_RBUTTONDOWN, WM_RBUTTONUP = 0x0204, 0x0205
WM_MBUTTONDOWN, WM_MBUTTONUP = 0x0207, 0x0208
WM_MOUSEWHEEL, WM_XBUTTONDOWN, WM_XBUTTONUP = 0x020A, 0x020B, 0x020C
MOUSEEVENTF_MOVE, MOUSEEVENTF_WHEEL = 0x0001, 0x0800
MOUSEEVENTF_VIRTUALDESK, MOUSEEVENTF_ABSOLUTE = 0x4000, 0x8000
MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0002, 0x0004
MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP = 0x0008, 0x0010
MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP = 0x0020, 0x0040
MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP = 0x0080, 0x0100
INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN = 76, 77
SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 78, 79
SM_CXSCREEN, SM_CYSCREEN = 0, 1
RECORD_MAX_EVENTS, RECORD_MAX_MS = 200000, 30 * 60 * 1000
DEFAULT_MOUSE_SAMPLE_MS = 10
MIN_MOUSE_SAMPLE_MS, MAX_MOUSE_SAMPLE_MS = 1, 1000

BUTTON_DOWN = {"left": MOUSEEVENTF_LEFTDOWN, "right": MOUSEEVENTF_RIGHTDOWN,
               "middle": MOUSEEVENTF_MIDDLEDOWN, "x1": MOUSEEVENTF_XDOWN, "x2": MOUSEEVENTF_XDOWN}
BUTTON_UP = {"left": MOUSEEVENTF_LEFTUP, "right": MOUSEEVENTF_RIGHTUP,
             "middle": MOUSEEVENTF_MIDDLEUP, "x1": MOUSEEVENTF_XUP, "x2": MOUSEEVENTF_XUP}


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", POINT), ("mouseData", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


_PROTOTYPES = {
    "SetWindowsHookExW": ((ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD), wintypes.HHOOK),
    "CallNextHookEx": ((wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM), LRESULT),
    "UnhookWindowsHookEx": ((wintypes.HHOOK,), wintypes.BOOL),
    "GetMessageW": ((ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT), ctypes.c_int),
    "PeekMessageW": ((ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT,
                      wintypes.UINT, wintypes.UINT), wintypes.BOOL),
    "PostThreadMessageW": ((wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM), wintypes.BOOL),
    "SendInput": ((wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int), wintypes.UINT),
    "GetSystemMetrics": ((ctypes.c_int,), ctypes.c_int),
    "GetKeyNameTextW": ((wintypes.LONG, wintypes.LPWSTR, ctypes.c_int), ctypes.c_int),
    "MapVirtualKeyW": ((wintypes.UINT, wintypes.UINT), wintypes.UINT),
    "SetProcessDpiAwarenessContext": ((ctypes.c_void_p,), wintypes.BOOL),
}
for _name, (_args, _result) in _PROTOTYPES.items():
    _fn = getattr(user32, _name)
    _fn.argtypes, _fn.restype = _args, _result
kernel32.GetCurrentThreadId.restype = wintypes.DWORD
user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))


def screen_geometry():
    geom = {"x": user32.GetSystemMetrics(SM_XVIRTUALSCREEN),
            "y": user32.GetSystemMetrics(SM_YVIRTUALSCREEN),
            "width": user32.GetSystemMetrics(SM_CXVIRTUALSCREEN),
            "height": user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)}
    if geom["width"] <= 0:
        geom = {"x": 0, "y": 0,
                "width": user32.GetSystemMetrics(SM_CXSCREEN),
                "height": user32.GetSystemMetrics(SM_CYSCREEN)}
    return geom


def key_name(vk, scan=0, extended=False):
    if not scan:
        scan = user32.MapVirtualKeyW(vk, 0) & 255
    lparam = (int(scan) & 255) << 16
    if extended:
        lparam |= 1 << 24
    buf = ctypes.create_unicode_buffer(128)
    if user32.GetKeyNameTextW(lparam, buf, 128):
        return buf.value
    return "VK_" + str(vk)


def normalize_point(x, y, geom):
    w = max(1, geom["width"] - 1)
    h = max(1, geom["height"] - 1)
    nx = round((int(x) - geom["x"]) * 65535 / w)
    ny = round((int(y) - geom["y"]) * 65535 / h)
    return max(0, min(65535, nx)), max(0, min(65535, ny))


def scale_point(x, y, source, target):
    sw = max(1, source["width"] - 1)
    sh = max(1, source["height"] - 1)
    tx = target["x"] + round((float(x) - source["x"]) / sw * max(1, target["width"] - 1))
    ty = target["y"] + round((float(y) - source["y"]) / sh * max(1, target["height"] - 1))
    tx = max(target["x"], min(target["x"] + target["width"] - 1, tx))
    ty = max(target["y"], min(target["y"] + target["height"] - 1, ty))
    return int(tx), int(ty)


def key_input(vk, scan, flags):
    inp = INPUT()
    inp.type = INPUT_KEYBOARD
    inp.ki = KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)
    return inp


def mouse_input(dx, dy, data, flags):
    inp = INPUT()
    inp.type = INPUT_MOUSE
    inp.mi = MOUSEINPUT(dx=dx, dy=dy, mouseData=data, dwFlags=flags, time=0, dwExtraInfo=0)
    return inp


def send_inputs(items):
    if not items:
        return 0
    array = (INPUT * len(items))(*items)
    return user32.SendInput(len(items), array, ctypes.sizeof(INPUT))


_CLICKS = {WM_LBUTTONDOWN: ("down", "left"), WM_LBUTTONUP: ("up", "left"),
           WM_RBUTTONDOWN: ("down", "right"), WM_RBUTTONUP: ("up", "right"),
           WM_MBUTTONDOWN: ("down", "middle"), WM_MBUTTONUP: ("up", "middle")}


class HookThread(threading.Thread):
    def __init__(self, on_key, on_mouse, on_hotkey):
        threading.Thread.__init__(self, name="input-hooks", daemon=True)
        self.on_key = on_key
        self.on_mouse = on_mouse
        self.on_hotkey = on_hotkey
        self.ready = threading.Event()
        self.error = ""
        self.thread_id = 0
        self.keyboard_hook = None
        self.mouse_hook = None
        self.keyboard_cb = None
        self.mouse_cb = None
        self.hotkey_down = set()

    def run(self):
        try:
            self.keyboard_cb = HOOKPROC(self.keyboard_proc)
            self.mouse_cb = HOOKPROC(self.mouse_proc)
            self.keyboard_hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self.keyboard_cb, None, 0)
            self.mouse_hook = user32.SetWindowsHookExW(WH_MOUSE_LL, self.mouse_cb, None, 0)
            if not (self.keyboard_hook and self.mouse_hook):
                self.error = "SetWindowsHookEx failed"
                return
            self.thread_id = kernel32.GetCurrentThreadId()
            msg = wintypes.MSG()
            user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_NOREMOVE)
            self.ready.set()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                pass
        except Exception as exc:
            self.error = str(exc)
        finally:
            if self.keyboard_hook:
                user32.UnhookWindowsHookEx(self.keyboard_hook)
            if self.mouse_hook:
                user32.UnhookWindowsHookEx(self.mouse_hook)
            self.ready.set()

    def stop(self):
        if self.thread_id:
            user32.PostThreadMessageW(self.thread_id, WM_QUIT, 0, 0)
        if self.is_alive():
            self.join(timeout=2)

    def keyboard_proc(self, ncode, wparam, lparam):
        if ncode >= 0:
            info = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
            if not info.flags & LLKHF_INJECTED:
                down = wparam in (WM_KEYDOWN, WM_SYSKEYDOWN)
                action = HOTKEYS.get(info.vkCode)
                if action:
                    if down:
                        if info.vkCode not in self.hotkey_down:
                            self.hotkey_down.add(info.vkCode)
                            self.on_hotkey(action)
                    else:
                        self.hotkey_down.discard(info.vkCode)
                else:
                    self.on_key(info.vkCode, info.scanCode,
                                bool(info.flags & LLKHF_EXTENDED), down)
        return user32.CallNextHookEx(None, ncode, wparam, lparam)

    def mouse_proc(self, ncode, wparam, lparam):
        if ncode >= 0:
            info = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
            if not info.flags & LLMHF_INJECTED:
                x, y = info.pt.x, info.pt.y
                if wparam == WM_MOUSEMOVE:
                    self.on_mouse("move", x, y)
                elif wparam == WM_MOUSEWHEEL:
                    delta = ctypes.c_short((info.mouseData >> 16) & 0xFFFF).value
                    self.on_mouse("wheel", x, y, None, delta)
                elif wparam in (WM_XBUTTONDOWN, WM_XBUTTONUP):
                    button = "x" + str((info.mouseData >> 16) & 0xFFFF)
                    self.on_mouse("down" if wparam == WM_XBUTTONDOWN else "up", x, y, button)
                else:
                    action, button = _CLICKS.get(wparam, (None, None))
                    if action:
                        self.on_mouse(action, x, y, button)
        return user32.CallNextHookEx(None, ncode, wparam, lparam)


class Recorder:
    def __init__(self):
        self.lock = threading.Lock()
        self.events = []
        self.active = False
        self.limit_reached = False
        self.t0 = 0.0
        self.last_move = 0.0
        self.mouse_sample_ms = DEFAULT_MOUSE_SAMPLE_MS

    def set_mouse_sample_interval_ms(self, value):
        value = max(MIN_MOUSE_SAMPLE_MS, min(MAX_MOUSE_SAMPLE_MS, int(value)))
        with self.lock:
            self.mouse_sample_ms = value
        return value

    def sample_interval_ms(self):
        with self.lock:
            return self.mouse_sample_ms

    def stats(self):
        with self.lock:
            elapsed = (time.perf_counter() - self.t0) * 1000 if self.active else 0.0
            return len(self.events), elapsed

    def start(self):
        with self.lock:
            self.events = []
            self.active = True
            self.limit_reached = False
            self.t0 = time.perf_counter()
            self.last_move = 0.0

    def append(self, event):
        now = time.perf_counter()
        with self.lock:
            if not self.active:
                return
            elapsed = (now - self.t0) * 1000
            event["t"] = round(elapsed, 2)
            event["delay"] = round(elapsed - self.events[-1]["t"], 2) if self.events else 0.0
            self.events.append(event)
            if len(self.events) >= RECORD_MAX_EVENTS or elapsed >= RECORD_MAX_MS:
                self.active = False
                self.limit_reached = True

    def add_key(self, vk, scan, extended, down):
        self.append({"type": "key", "action": "down" if down else "up",
                     "vk": int(vk), "scan": int(scan), "extended": bool(extended)})

    def add_mouse(self, action, x, y, button=None, delta=0):
        if action == "move":
            now = time.perf_counter()
            with self.lock:
                if now - self.last_move < self.mouse_sample_ms / 1000:
                    return
                self.last_move = now
        event = {"type": "mouse", "action": action, "x": int(x), "y": int(y)}
        if button:
            event["button"] = button
        if action == "wheel":
            event["delta"] = int(delta)
        self.append(event)

    def stop(self, name, screen):
        with self.lock:
            self.active = False
            raw = list(self.events)
        events = []
        previous = 0.0
        base = raw[0]["t"] if raw else 0.0
        for event in raw:
            t = max(0.0, round(event["t"] - base, 2))
            new_event = dict(event)
            new_event["t"] = t
            new_event["delay"] = round(max(0.0, t - previous), 2)
            events.append(new_event)
            previous = t
        return {"version": 1, "name": name,
                "created_at": datetime.now().isoformat(timespec="seconds"),
                "duration_ms": previous, "screen": screen, "events": events}


class ScenarioStore:
    def __init__(self, root):
        self.dir = Path(root).resolve() / "records"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()

    def save(self, scenario):
        with self.lock:
            highest = 0
            for path in self.dir.glob("file_*.json"):
                match = re.fullmatch(r"file_(\d+)", path.stem)
                if match:
                    highest = max(highest, int(match.group(1)))
            name = "file_" + str(highest + 1)
            path = self.dir / (name + ".json")
            data = dict(scenario)
            data["name"] = name
            tmp = path.with_suffix(".json.tmp")
            try:
                with open(tmp, "w", encoding="utf-8") as fh:
                    fh.write(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp, path)
            except Exception:
                try:
                    tmp.unlink()
                except OSError:
                    pass
                raise
            return path

    def load(self, name):
        with open(self.dir / (name + ".json"), "r", encoding="utf-8") as fh:
            return json.load(fh)

    def list(self):
        items = []
        for path in self.dir.glob("*.json"):
            try:
                items.append((path.stat().st_mtime, path))
            except OSError:
                continue
        items.sort(key=lambda item: item[0], reverse=True)
        rows = []
        for mtime, path in items:
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    raw = json.load(fh)
                rows.append({"name": path.stem,
                             "events": len(raw.get("events", [])),
                             "duration_ms": float(raw.get("duration_ms", 0)),
                             "mtime": mtime})
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                continue
        return rows
