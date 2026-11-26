"""Record layer: Win32 input capture, recorder buffer and records storage."""

from __future__ import annotations

import ctypes
import json
import math
import os
import queue
import re
import threading
import time
from collections import OrderedDict
from ctypes import wintypes
from datetime import datetime
from pathlib import Path

if os.name != "nt":
    raise RuntimeError("This project runs on Windows only.")

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

ULONG_PTR = wintypes.WPARAM
LRESULT = ctypes.c_ssize_t
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

HOTKEYS = {0x76: "pause", 0x77: "toggle_record", 0x78: "play", 0x79: "stop"}
KEY_LABELS = {"pause": "F7", "toggle_record": "F8", "play": "F9", "stop": "F10"}

WH_KEYBOARD_LL, WH_MOUSE_LL = 13, 14
WM_QUIT = 0x0012
PM_NOREMOVE = 0x0000

WM_KEYDOWN, WM_KEYUP = 0x0100, 0x0101
WM_SYSKEYDOWN, WM_SYSKEYUP = 0x0104, 0x0105
LLKHF_EXTENDED = 0x01
LLKHF_INJECTED = 0x10
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008

WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0201, 0x0202
WM_RBUTTONDOWN, WM_RBUTTONUP = 0x0204, 0x0205
WM_MBUTTONDOWN, WM_MBUTTONUP = 0x0207, 0x0208
WM_MOUSEWHEEL = 0x020A
WM_XBUTTONDOWN, WM_XBUTTONUP = 0x020B, 0x020C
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
INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
THREAD_PRIORITY_HIGHEST = 2

SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN = 76, 77
SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 78, 79
SM_CXSCREEN, SM_CYSCREEN = 0, 1

RECORD_MAX_EVENTS = 200_000
RECORD_MAX_MS = 30 * 60 * 1000
DEFAULT_MOUSE_SAMPLE_MS = 10
MIN_MOUSE_SAMPLE_MS = 1
MAX_MOUSE_SAMPLE_MS = 1000

SCHEMA_VERSION = 1
MAX_EVENTS = 200_000
MAX_EVENT_MS = 24 * 60 * 60 * 1000
BUTTONS = {"left", "right", "middle", "x1", "x2"}
NAME_RE = re.compile(r"[^\w.-]+")
RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL",
                  *(f"COM{i}" for i in range(1, 10)),
                  *(f"LPT{i}" for i in range(1, 10))}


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


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD),
                ("wParamH", wintypes.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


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
kernel32.GetCurrentThread.restype = wintypes.HANDLE
kernel32.SetThreadPriority.argtypes = (wintypes.HANDLE, ctypes.c_int)
kernel32.SetThreadPriority.restype = wintypes.BOOL


def enable_dpi_awareness() -> None:
    try:
        user32.SetProcessDpiAwarenessContext.argtypes = (ctypes.c_void_p,)
        user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass


def screen_geometry() -> dict[str, int]:
    geom = {
        "x": user32.GetSystemMetrics(SM_XVIRTUALSCREEN),
        "y": user32.GetSystemMetrics(SM_YVIRTUALSCREEN),
        "width": user32.GetSystemMetrics(SM_CXVIRTUALSCREEN),
        "height": user32.GetSystemMetrics(SM_CYVIRTUALSCREEN),
    }
    if geom["width"] <= 0 or geom["height"] <= 0:
        geom = {"x": 0, "y": 0,
                "width": user32.GetSystemMetrics(SM_CXSCREEN),
                "height": user32.GetSystemMetrics(SM_CYSCREEN)}
    return geom


def key_name(vk: int, scan: int = 0, extended: bool = False) -> str:
    if not scan:
        scan = user32.MapVirtualKeyW(vk, 0) & 0xFF
    lparam = (int(scan) & 0xFF) << 16
    if extended:
        lparam |= 1 << 24
    buf = ctypes.create_unicode_buffer(128)
    if user32.GetKeyNameTextW(lparam, buf, len(buf)):
        return buf.value
    return f"VK_{int(vk):02X}"


def normalize_point(x: int, y: int, geom: dict[str, int]) -> tuple[int, int]:
    w, h = max(1, geom["width"] - 1), max(1, geom["height"] - 1)
    nx = round((int(x) - geom["x"]) * 65535 / w)
    ny = round((int(y) - geom["y"]) * 65535 / h)
    return max(0, min(65535, nx)), max(0, min(65535, ny))


def scale_point(x: int, y: int, source: dict[str, int],
                target: dict[str, int]) -> tuple[int, int]:
    sw, sh = max(1, source["width"] - 1), max(1, source["height"] - 1)
    ratio_x = (float(x) - source["x"]) / sw
    ratio_y = (float(y) - source["y"]) / sh
    tx = target["x"] + round(ratio_x * max(1, target["width"] - 1))
    ty = target["y"] + round(ratio_y * max(1, target["height"] - 1))
    tx = max(target["x"], min(target["x"] + target["width"] - 1, tx))
    ty = max(target["y"], min(target["y"] + target["height"] - 1, ty))
    return int(tx), int(ty)


def key_input(vk: int, scan: int, flags: int) -> INPUT:
    inp = INPUT()
    inp.type = INPUT_KEYBOARD
    inp.ki = KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)
    return inp


def mouse_input(dx: int, dy: int, data: int, flags: int) -> INPUT:
    inp = INPUT()
    inp.type = INPUT_MOUSE
    inp.mi = MOUSEINPUT(dx=dx, dy=dy, mouseData=data, dwFlags=flags, time=0, dwExtraInfo=0)
    return inp


def send_inputs(items: list[INPUT]) -> None:
    if not items:
        return
    ctypes.set_last_error(0)
    array = (INPUT * len(items))(*items)
    sent = user32.SendInput(len(items), array, ctypes.sizeof(INPUT))
    if sent != len(items):
        raise OSError(ctypes.get_last_error() or 1, "SendInput was blocked")


class HookThread(threading.Thread):
    def __init__(self, on_key, on_mouse, on_hotkey,
                 hotkeys: dict[int, str] | None = None) -> None:
        super().__init__(name="input-hooks", daemon=True)
        self.on_key = on_key
        self.on_mouse = on_mouse
        self.on_hotkey = on_hotkey
        self.ready = threading.Event()
        self.error = ""
        self._thread_id = 0
        self._keyboard_hook = None
        self._mouse_hook = None
        self._keyboard_cb = None
        self._mouse_cb = None
        self._hotkeys = dict(hotkeys or {})
        self._hotkey_down: set[int] = set()

    def run(self) -> None:
        try:
            kernel32.SetThreadPriority(kernel32.GetCurrentThread(), THREAD_PRIORITY_HIGHEST)
        except Exception:
            pass
        self._keyboard_cb = HOOKPROC(self._keyboard_proc)
        self._mouse_cb = HOOKPROC(self._mouse_proc)
        self._keyboard_hook = user32.SetWindowsHookExW(
            WH_KEYBOARD_LL, self._keyboard_cb, None, 0)
        self._mouse_hook = user32.SetWindowsHookExW(
            WH_MOUSE_LL, self._mouse_cb, None, 0)
        if not self._keyboard_hook or not self._mouse_hook:
            self.error = f"SetWindowsHookEx failed (error {ctypes.get_last_error()})"
            self._unhook()
            self.ready.set()
            return
        self._thread_id = kernel32.GetCurrentThreadId()
        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_NOREMOVE)
        self.ready.set()
        while True:
            if user32.GetMessageW(ctypes.byref(msg), None, 0, 0) in (0, -1):
                break
        self._unhook()

    def stop(self) -> None:
        if self._thread_id:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        self.ready.wait(0.2)
        if self.is_alive():
            self.join(timeout=2)

    def _unhook(self) -> None:
        if self._keyboard_hook:
            user32.UnhookWindowsHookEx(self._keyboard_hook)
            self._keyboard_hook = None
        if self._mouse_hook:
            user32.UnhookWindowsHookEx(self._mouse_hook)
            self._mouse_hook = None

    def _keyboard_proc(self, ncode, wparam, lparam):
        try:
            if ncode >= 0:
                info = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                if not (info.flags & LLKHF_INJECTED):
                    down = wparam in (WM_KEYDOWN, WM_SYSKEYDOWN)
                    action = self._hotkeys.get(info.vkCode)
                    if action:
                        if down:
                            if info.vkCode not in self._hotkey_down:
                                self._hotkey_down.add(info.vkCode)
                                self.on_hotkey(action)
                        else:
                            self._hotkey_down.discard(info.vkCode)
                    else:
                        self.on_key(info.vkCode, info.scanCode,
                                    bool(info.flags & LLKHF_EXTENDED), down)
        except Exception:
            pass
        return user32.CallNextHookEx(None, ncode, wparam, lparam)

    def _mouse_proc(self, ncode, wparam, lparam):
        try:
            if ncode >= 0:
                info = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                if not (info.flags & LLMHF_INJECTED):
                    x, y = info.pt.x, info.pt.y
                    if wparam == WM_MOUSEMOVE:
                        self.on_mouse("move", x, y)
                    elif wparam in _MOUSE_BUTTONS:
                        action, button = _MOUSE_BUTTONS[wparam]
                        if button is None:
                            button = f"x{(info.mouseData >> 16) & 0xFFFF}"
                        self.on_mouse(action, x, y, button)
                    elif wparam == WM_MOUSEWHEEL:
                        delta = ctypes.c_short((info.mouseData >> 16) & 0xFFFF).value
                        self.on_mouse("wheel", x, y, None, delta)
        except Exception:
            pass
        return user32.CallNextHookEx(None, ncode, wparam, lparam)


_MOUSE_BUTTONS = {
    WM_LBUTTONDOWN: ("down", "left"), WM_LBUTTONUP: ("up", "left"),
    WM_RBUTTONDOWN: ("down", "right"), WM_RBUTTONUP: ("up", "right"),
    WM_MBUTTONDOWN: ("down", "middle"), WM_MBUTTONUP: ("up", "middle"),
    WM_XBUTTONDOWN: ("down", None), WM_XBUTTONUP: ("up", None),
}


class Recorder:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.events: list[dict] = []
        self.active = False
        self.limit_reached = False
        self._t0 = 0.0
        self._last_move = 0.0
        self._mouse_sample_ms = DEFAULT_MOUSE_SAMPLE_MS

    def mouse_sample_interval_ms(self) -> int:
        return self._mouse_sample_ms

    def set_mouse_sample_interval_ms(self, value: int) -> int:
        value = max(MIN_MOUSE_SAMPLE_MS, min(MAX_MOUSE_SAMPLE_MS, int(value)))
        with self._lock:
            self._mouse_sample_ms = value
        return value

    def start(self) -> None:
        with self._lock:
            self.events = []
            self.active = True
            self.limit_reached = False
            self._t0 = time.perf_counter()
            self._last_move = 0.0

    def elapsed_ms(self) -> float:
        return (time.perf_counter() - self._t0) * 1000 if self.active else 0.0

    def _append(self, event: dict) -> None:
        now = time.perf_counter()
        with self._lock:
            if not self.active:
                return
            elapsed = (now - self._t0) * 1000
            event["t"] = round(elapsed, 2)
            event["delay"] = round(elapsed - self.events[-1]["t"], 2) if self.events else 0.0
            self.events.append(event)
            if len(self.events) >= RECORD_MAX_EVENTS or elapsed >= RECORD_MAX_MS:
                self.active = False
                self.limit_reached = True

    def add_key(self, vk: int, scan: int, extended: bool, down: bool) -> None:
        self._append({"type": "key", "action": "down" if down else "up",
                      "vk": int(vk), "scan": int(scan), "extended": bool(extended)})

    def add_mouse(self, action: str, x: int, y: int, button: str | None = None,
                  delta: int = 0) -> None:
        now = time.perf_counter()
        if action == "move":
            if now - self._last_move < MOVE_INTERVAL_S:
                return
            self._last_move = now
        event = {"type": "mouse", "action": action, "x": int(x), "y": int(y)}
        if button:
            event["button"] = button
        if action == "wheel":
            event["delta"] = int(delta)
        self._append(event)

    def stop(self, name: str, screen: dict[str, int]) -> dict:
        with self._lock:
            self.active = False
            raw = self.events
        normalized: list[dict] = []
        previous = 0.0
        base = raw[0]["t"] if raw else 0.0
        for event in raw:
            t = max(0.0, round(event["t"] - base, 2))
            normalized.append({**event, "t": t,
                               "delay": round(max(0.0, t - previous), 2)})
            previous = t
        return {
            "version": 1,
            "name": name,
            "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "duration_ms": previous,
            "screen": dict(screen),
            "events": normalized,
        }

    def count(self) -> int:
        return len(self.events)


def safe_name(name: str) -> str:
    stem = Path(str(name)).stem
    stem = NAME_RE.sub("_", stem).strip("._-")[:80]
    if not stem:
        stem = f"scenario_{int(time.time())}"
    if stem.upper() in RESERVED_NAMES:
        stem = f"_{stem}"
    return stem


def _number(value, label: str, *, integer: bool = False) -> float | int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number")
    if not math.isfinite(value):
        raise ValueError(f"{label} must be finite")
    if integer:
        if float(value) != int(value):
            raise ValueError(f"{label} must be an integer")
        return int(value)
    return float(value)


def _screen(data) -> dict[str, int]:
    if not isinstance(data, dict):
        raise ValueError("screen metadata is missing")
    geom = {k: _number(data.get(k), f"screen.{k}", integer=True)
            for k in ("x", "y", "width", "height")}
    if not (0 < geom["width"] <= 100_000 and 0 < geom["height"] <= 100_000):
        raise ValueError("screen width/height are invalid")
    if abs(geom["x"]) > 1_000_000 or abs(geom["y"]) > 1_000_000:
        raise ValueError("screen origin is invalid")
    return geom


def _clean_event(raw: dict, index: int) -> dict:
    where = f"events[{index}]"
    if not isinstance(raw, dict):
        raise ValueError(f"{where} must be an object")
    t = _number(raw.get("t"), f"{where}.t")
    if not (0 <= t <= MAX_EVENT_MS):
        raise ValueError(f"{where}.t is out of range")
    kind = raw.get("type")
    if kind == "key":
        action = raw.get("action")
        if action not in ("down", "up"):
            raise ValueError(f"{where}.action must be down/up")
        vk = _number(raw.get("vk"), f"{where}.vk", integer=True)
        scan = _number(raw.get("scan"), f"{where}.scan", integer=True)
        if not (0 <= vk <= 255 and 0 <= scan <= 255) or (vk == 0 and scan == 0):
            raise ValueError(f"{where} has an invalid key code")
        return {"type": "key", "action": action, "vk": vk, "scan": scan,
                "extended": bool(raw.get("extended", False)), "t": t}
    if kind == "mouse":
        action = raw.get("action")
        if action not in ("move", "down", "up", "wheel"):
            raise ValueError(f"{where}.action is invalid")
        x = _number(raw.get("x"), f"{where}.x", integer=True)
        y = _number(raw.get("y"), f"{where}.y", integer=True)
        if abs(x) > 1_000_000 or abs(y) > 1_000_000:
            raise ValueError(f"{where} coordinates are out of range")
        event = {"type": "mouse", "action": action, "x": x, "y": y, "t": t}
        if action in ("down", "up"):
            button = raw.get("button")
            if button not in BUTTONS:
                raise ValueError(f"{where}.button is invalid")
            event["button"] = button
        if action == "wheel":
            delta = _number(raw.get("delta"), f"{where}.delta", integer=True)
            if not (-100_000 <= delta <= 100_000):
                raise ValueError(f"{where}.delta is out of range")
            event["delta"] = delta
        return event
    raise ValueError(f"{where}.type must be key or mouse")


def validate_scenario(data: dict, *, fallback_name: str = "scenario") -> dict:
    if not isinstance(data, dict):
        raise ValueError("scenario root must be a JSON object")
    version = data.get("version", SCHEMA_VERSION)
    if version != SCHEMA_VERSION:
        raise ValueError(f"unsupported scenario version: {version!r}")
    raw_events = data.get("events")
    if not isinstance(raw_events, list) or not raw_events:
        raise ValueError("scenario has no events")
    if len(raw_events) > MAX_EVENTS:
        raise ValueError(f"scenario exceeds {MAX_EVENTS:,} events")
    events = [_clean_event(e, i) for i, e in enumerate(raw_events)]
    events.sort(key=lambda e: e["t"])
    previous = 0.0
    for event in events:
        event["delay"] = round(max(0.0, event["t"] - previous), 2)
        previous = event["t"]
    created = data.get("created_at")
    if not isinstance(created, str) or not created:
        created = time.strftime("%Y-%m-%dT%H:%M:%S")
    return {
        "version": SCHEMA_VERSION,
        "name": safe_name(data.get("name") or fallback_name),
        "created_at": created[:40],
        "duration_ms": previous,
        "screen": _screen(data.get("screen")),
        "events": events,
    }


class AuditLog:
    """Producer-consumer audit writer: the UI/engine never blocks on disk."""

    def __init__(self, directory: Path) -> None:
        self.path = Path(directory).resolve() / "audit.log"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._queue: queue.Queue = queue.Queue(maxsize=1000)
        self._thread = threading.Thread(target=self._run, name="audit-writer", daemon=True)
        self._thread.start()

    def write(self, message: str) -> None:
        try:
            self._queue.put_nowait((datetime.now().isoformat(timespec="seconds"), message))
        except queue.Full:
            pass

    def _run(self) -> None:
        try:
            with self.path.open("a", encoding="utf-8") as fh:
                while True:
                    item = self._queue.get()
                    if item is None:
                        break
                    fh.write(f"{item[0]} {item[1]}\n")
                    fh.flush()
        except OSError:
            pass

    def close(self) -> None:
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        self._thread.join(timeout=1)


class ScenarioStore:
    def __init__(self, root: Path) -> None:
        self.dir = Path(root).resolve() / "records"
        self.dir.mkdir(parents=True, exist_ok=True)
        self._cache: OrderedDict[str, dict] = OrderedDict()
        self._cache_lock = threading.Lock()
        self._cache_limit = 8

    def _path(self, name: str) -> Path:
        path = (self.dir / f"{safe_name(name)}.json").resolve()
        if path.parent != self.dir:
            raise ValueError("invalid scenario path")
        return path

    def normalize_names(self) -> int:
        files = [p for p in self.dir.glob("*.json") if p.is_file()]
        files.sort(key=lambda p: (p.stat().st_mtime_ns, p.name))
        moves: list[tuple[Path, Path]] = []
        for number, source in enumerate(files, 1):
            target = self.dir / f"file_{number}.json"
            if source.name == target.name:
                continue
            temp = self.dir / f"_migrate_{os.getpid()}_{time.time_ns()}_{number}.json"
            os.replace(source, temp)
            moves.append((temp, target))
        for temp, target in moves:
            os.replace(temp, target)
        with self._cache_lock:
            self._cache.clear()
        return len(files)

    def new_name(self) -> str:
        self.normalize_names()
        highest = 0
        for path in self.dir.glob("file_*.json"):
            match = re.fullmatch(r"file_(\d+)", path.stem)
            if match:
                highest = max(highest, int(match.group(1)))
        return f"file_{highest + 1}"

    def save(self, scenario: dict, name: str | None = None) -> Path:
        self.dir.mkdir(parents=True, exist_ok=True)
        chosen = safe_name(name or scenario.get("name") or self.new_name())
        data = validate_scenario({**scenario, "name": chosen}, fallback_name=chosen)
        path = self._path(chosen)
        tmp = path.with_name(f".{path.stem}.{os.getpid()}.tmp")
        try:
            with tmp.open("w", encoding="utf-8") as fh:
                fh.write(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
        with self._cache_lock:
            self._cache.pop(path.stem, None)
        return path

    def load(self, name: str) -> dict:
        path = self._path(name)
        if not path.exists():
            raise FileNotFoundError(f"scenario not found: {path.name}")
        key = path.stem
        with self._cache_lock:
            cached = self._cache.get(key)
            if cached is not None:
                self._cache.move_to_end(key)
                return cached
        raw = json.loads(path.read_text(encoding="utf-8"))
        data = validate_scenario(raw, fallback_name=path.stem)
        data["name"] = path.stem
        with self._cache_lock:
            self._cache[key] = data
            self._cache.move_to_end(key)
            while len(self._cache) > self._cache_limit:
                self._cache.popitem(last=False)
        return data

    def latest(self) -> dict | None:
        files = sorted(self.dir.glob("*.json"),
                       key=lambda p: p.stat().st_mtime, reverse=True)
        for path in files:
            try:
                return self.load(path.stem)
            except (ValueError, OSError, json.JSONDecodeError):
                continue
        return None

    def list(self) -> list[dict]:
        rows = []
        for path in sorted(self.dir.glob("*.json"),
                           key=lambda p: p.stat().st_mtime, reverse=True):
            try:
                stat = path.stat()
                raw = json.loads(path.read_text(encoding="utf-8"))
                rows.append({
                    "name": path.stem,
                    "file": path.name,
                    "events": len(raw.get("events", [])),
                    "duration_ms": float(raw.get("duration_ms", 0)),
                    "created_at": str(raw.get("created_at", "")),
                    "size_kb": round(stat.st_size / 1024, 1),
                    "mtime": stat.st_mtime,
                })
            except (ValueError, OSError, json.JSONDecodeError):
                continue
        return rows
