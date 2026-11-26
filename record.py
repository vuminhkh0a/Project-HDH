"""Win32 Hooks capture and record storage."""

import ctypes
import json
import os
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

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
WM_QUIT = 0x0012
PM_NOREMOVE = 0

WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
LLKHF_EXTENDED = 0x01
LLKHF_INJECTED = 0x10
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008

WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
WM_MBUTTONDOWN = 0x0207
WM_MBUTTONUP = 0x0208
WM_MOUSEWHEEL = 0x020A
WM_XBUTTONDOWN = 0x020B
WM_XBUTTONUP = 0x020C
LLMHF_INJECTED = 0x01
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_XDOWN = 0x0080
MOUSEEVENTF_XUP = 0x0100
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79
SM_CXSCREEN = 0
SM_CYSCREEN = 1

RECORD_MAX_EVENTS = 200000
RECORD_MAX_MS = 30 * 60 * 1000
DEFAULT_MOUSE_SAMPLE_MS = 10
MIN_MOUSE_SAMPLE_MS = 1
MAX_MOUSE_SAMPLE_MS = 1000


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD),
                ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", POINT), ("mouseData", wintypes.DWORD),
                ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


user32.SetWindowsHookExW.argtypes = (ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD)
user32.SetWindowsHookExW.restype = wintypes.HHOOK
user32.CallNextHookEx.argtypes = (wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
user32.CallNextHookEx.restype = LRESULT
user32.UnhookWindowsHookEx.argtypes = (wintypes.HHOOK,)
user32.UnhookWindowsHookEx.restype = wintypes.BOOL
user32.GetMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT)
user32.GetMessageW.restype = ctypes.c_int
user32.PeekMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT,
                                wintypes.UINT, wintypes.UINT)
user32.PeekMessageW.restype = wintypes.BOOL
user32.PostThreadMessageW.argtypes = (wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
user32.PostThreadMessageW.restype = wintypes.BOOL
user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = wintypes.UINT
user32.GetSystemMetrics.argtypes = (ctypes.c_int,)
user32.GetSystemMetrics.restype = ctypes.c_int
user32.GetKeyNameTextW.argtypes = (wintypes.LONG, wintypes.LPWSTR, ctypes.c_int)
user32.GetKeyNameTextW.restype = ctypes.c_int
user32.MapVirtualKeyW.argtypes = (wintypes.UINT, wintypes.UINT)
user32.MapVirtualKeyW.restype = wintypes.UINT
kernel32.GetCurrentThreadId.restype = wintypes.DWORD

user32.SetProcessDpiAwarenessContext.argtypes = (ctypes.c_void_p,)
user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))


def screen_geometry():
    geom = {
        "x": user32.GetSystemMetrics(SM_XVIRTUALSCREEN),
        "y": user32.GetSystemMetrics(SM_YVIRTUALSCREEN),
        "width": user32.GetSystemMetrics(SM_CXVIRTUALSCREEN),
        "height": user32.GetSystemMetrics(SM_CYVIRTUALSCREEN),
    }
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
        lparam = lparam | (1 << 24)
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
        return
    array = (INPUT * len(items))(*items)
    user32.SendInput(len(items), array, ctypes.sizeof(INPUT))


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
        self.keyboard_cb = HOOKPROC(self.keyboard_proc)
        self.mouse_cb = HOOKPROC(self.mouse_proc)
        self.keyboard_hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self.keyboard_cb, None, 0)
        self.mouse_hook = user32.SetWindowsHookExW(WH_MOUSE_LL, self.mouse_cb, None, 0)
        if not self.keyboard_hook or not self.mouse_hook:
            self.error = "SetWindowsHookEx failed"
            self.ready.set()
            return
        self.thread_id = kernel32.GetCurrentThreadId()
        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_NOREMOVE)
        self.ready.set()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            pass
        user32.UnhookWindowsHookEx(self.keyboard_hook)
        user32.UnhookWindowsHookEx(self.mouse_hook)

    def stop(self):
        if self.thread_id:
            user32.PostThreadMessageW(self.thread_id, WM_QUIT, 0, 0)
        self.ready.wait(0.2)
        if self.is_alive():
            self.join(timeout=2)

    def keyboard_proc(self, ncode, wparam, lparam):
        if ncode >= 0:
            info = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
            if not (info.flags & LLKHF_INJECTED):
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
            if not (info.flags & LLMHF_INJECTED):
                x = info.pt.x
                y = info.pt.y
                if wparam == WM_MOUSEMOVE:
                    self.on_mouse("move", x, y)
                elif wparam == WM_LBUTTONDOWN:
                    self.on_mouse("down", x, y, "left")
                elif wparam == WM_LBUTTONUP:
                    self.on_mouse("up", x, y, "left")
                elif wparam == WM_RBUTTONDOWN:
                    self.on_mouse("down", x, y, "right")
                elif wparam == WM_RBUTTONUP:
                    self.on_mouse("up", x, y, "right")
                elif wparam == WM_MBUTTONDOWN:
                    self.on_mouse("down", x, y, "middle")
                elif wparam == WM_MBUTTONUP:
                    self.on_mouse("up", x, y, "middle")
                elif wparam == WM_XBUTTONDOWN:
                    self.on_mouse("down", x, y, "x" + str((info.mouseData >> 16) & 65535))
                elif wparam == WM_XBUTTONUP:
                    self.on_mouse("up", x, y, "x" + str((info.mouseData >> 16) & 65535))
                elif wparam == WM_MOUSEWHEEL:
                    delta = ctypes.c_short((info.mouseData >> 16) & 65535).value
                    self.on_mouse("wheel", x, y, None, delta)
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
        self.lock.acquire()
        self.mouse_sample_ms = value
        self.lock.release()
        return value

    def start(self):
        self.lock.acquire()
        self.events = []
        self.active = True
        self.limit_reached = False
        self.t0 = time.perf_counter()
        self.last_move = 0.0
        self.lock.release()

    def append(self, event):
        now = time.perf_counter()
        self.lock.acquire()
        if not self.active:
            self.lock.release()
            return
        elapsed = (now - self.t0) * 1000
        event["t"] = round(elapsed, 2)
        if self.events:
            event["delay"] = round(elapsed - self.events[-1]["t"], 2)
        else:
            event["delay"] = 0.0
        self.events.append(event)
        if len(self.events) >= RECORD_MAX_EVENTS or elapsed >= RECORD_MAX_MS:
            self.active = False
            self.limit_reached = True
        self.lock.release()

    def add_key(self, vk, scan, extended, down):
        self.append({"type": "key", "action": "down" if down else "up",
                     "vk": int(vk), "scan": int(scan), "extended": bool(extended)})

    def add_mouse(self, action, x, y, button=None, delta=0):
        now = time.perf_counter()
        if action == "move":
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
        self.lock.acquire()
        self.active = False
        raw = list(self.events)
        self.lock.release()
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

    def save(self, scenario):
        self.dir.mkdir(parents=True, exist_ok=True)
        highest = 0
        for path in self.dir.glob("file_*.json"):
            number = path.stem.split("_")
            if len(number) == 2 and number[1].isdigit():
                highest = max(highest, int(number[1]))
        chosen = "file_" + str(highest + 1)
        scenario["name"] = chosen
        path = self.dir / (chosen + ".json")
        fh = open(path, "w", encoding="utf-8")
        fh.write(json.dumps(scenario, ensure_ascii=False, separators=(",", ":")))
        fh.close()
        return path

    def load(self, name):
        fh = open(self.dir / (name + ".json"), "r", encoding="utf-8")
        text = fh.read()
        fh.close()
        return json.loads(text)

    def list(self):
        rows = []
        files = sorted(self.dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        for path in files:
            fh = open(path, "r", encoding="utf-8")
            raw = json.loads(fh.read())
            fh.close()
            rows.append({"name": path.stem, "events": len(raw.get("events", [])),
                         "duration_ms": float(raw.get("duration_ms", 0)),
                         "mtime": path.stat().st_mtime})
        return rows
