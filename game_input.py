"""Windows press/release input for the phrase wheels."""

import ctypes
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass
import os
import threading

import win32api
import win32gui
import win32process


MOUSE_BUTTONS = {"mouse:4": "Mouse4", "mouse:5": "Mouse5", "mouse:3": "Средняя кнопка мыши"}
KEYBOARD_BUTTONS = {
    **{f"key:{ord(char)}": char for char in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"},
    **{f"key:{111 + index}": f"F{index}" for index in range(1, 25) if index != 12},
    **{f"key:{96 + index}": f"Num {index}" for index in range(10)},
    "key:8": "Backspace", "key:9": "Tab", "key:32": "Пробел", "key:33": "Page Up", "key:34": "Page Down",
    "key:35": "End", "key:36": "Home", "key:37": "←", "key:38": "↑",
    "key:39": "→", "key:40": "↓", "key:45": "Insert", "key:46": "Delete",
    "key:106": "Num *", "key:107": "Num +", "key:109": "Num −", "key:110": "Num .", "key:111": "Num /",
}
TRIGGER_NAMES = {**MOUSE_BUTTONS, **KEYBOARD_BUTTONS}

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
WM_QUIT = 0x0012
WM_XBUTTONDOWN = 0x020B
WM_XBUTTONUP = 0x020C
MOUSE_MESSAGES = {
    0x0201: ("mouse:1", True), 0x0202: ("mouse:1", False),
    0x0204: ("mouse:2", True), 0x0205: ("mouse:2", False),
    0x0207: ("mouse:3", True), 0x0208: ("mouse:3", False),
}
MODIFIERS = (0x10, 0x11, 0x12, 0x5B, 0x5C)
MODIFIER_TRIGGERS = {f"key:{key}" for key in (*MODIFIERS, *range(0xA0, 0xA6))}
TEXT_SHORTCUTS = {0x1E: "select_all", 0x2E: "<<Copy>>", 0x2F: "<<Paste>>", 0x2D: "<<Cut>>"}
HOOK_PROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)


class MouseHookData(ctypes.Structure):
    _fields_ = [("pt", wintypes.POINT), ("mouse_data", wintypes.DWORD)]


class KeyboardHookData(ctypes.Structure):
    _fields_ = [("virtual_key", wintypes.DWORD), ("scan_code", wintypes.DWORD), ("flags", wintypes.DWORD)]


@dataclass(eq=False, frozen=True)
class WheelSession:
    trigger: str


@dataclass(eq=False, frozen=True)
class TriggerCapture:
    hwnd: int
    receive: Callable


class WheelInput:
    def __init__(self, events):
        self.events = events
        self.triggers = frozenset()
        self.active = None
        self.capture = None
        self.text_editor = None
        self.text_keys_down = set()
        self.game_enabled = False
        self.state_lock = threading.Lock()
        self.suppressed = set()
        self.thread_id = None
        self.available = False
        self.closed = threading.Event()
        self.thread = threading.Thread(target=self._listen, daemon=True, name="wheel-input")
        self.thread.start()

    def configure(self, enabled, triggers):
        with self.state_lock:
            self.game_enabled = enabled
            self.triggers = frozenset(triggers) if enabled else frozenset()
            if not enabled:
                self.active = None

    def cancel(self, session):
        with self.state_lock:
            if self.active is session:
                self.active = None

    def start_capture(self, hwnd, receive):
        with self.state_lock:
            self.capture = TriggerCapture(hwnd, receive)
            return self.capture

    def stop_capture(self, capture):
        with self.state_lock:
            if self.capture is capture:
                self.capture = None

    def focus_text_editor(self, hwnd, widget):
        with self.state_lock:
            if self.text_editor != (hwnd, widget):
                self.text_editor = (hwnd, widget)

    def blur_text_editor(self, widget):
        with self.state_lock:
            if self.text_editor is not None and self.text_editor[1] is widget:
                self.text_editor = None

    def _handle_text_shortcut(self, key, pressed):
        # These four scan codes identify physical keys, regardless of the active layout.
        scan_code = key.scan_code
        action = TEXT_SHORTCUTS.get(scan_code)
        if not action or key.flags & 0x01:  # extended keys have a different identity
            return False
        with self.state_lock:
            if scan_code in self.text_keys_down:
                if not pressed:
                    self.text_keys_down.discard(scan_code)
                return True
            target = self.text_editor
            if not pressed or target is None or key.flags & 0x20:
                return False
            if not win32api.GetAsyncKeyState(0x11) & 0x8000:
                return False
            if any(win32api.GetAsyncKeyState(modifier) & 0x8000 for modifier in (0x12, 0x5B, 0x5C)):
                return False
            if win32gui.GetForegroundWindow() != target[0]:
                return False
            self.text_keys_down.add(scan_code)
            self.events.put(("text_shortcut", target, action))
            return True

    def close(self):
        self.closed.set()
        if self.thread_id is not None:
            ctypes.windll.user32.PostThreadMessageW(self.thread_id, WM_QUIT, 0, 0)
        self.thread.join(timeout=0.5)

    def _handle(self, trigger, pressed, cursor=None):
        with self.state_lock:
            return self._handle_locked(trigger, pressed, cursor)

    def _handle_locked(self, trigger, pressed, cursor):
        if not pressed:
            if trigger not in self.suppressed:
                return False
            self.suppressed.discard(trigger)
            if self.active is not None and trigger == self.active.trigger:
                session = self.active
                self.active = None
                if cursor is None:
                    try:
                        cursor = win32api.GetCursorPos()
                    except win32api.error:
                        pass
                self.events.put(("release", session, cursor))
            return True

        if trigger in self.suppressed:
            return True
        capture = self.capture
        if capture is not None and win32gui.GetForegroundWindow() == capture.hwnd:
            if trigger == "mouse:1" or trigger in MODIFIER_TRIGGERS:
                return False
            if trigger.startswith("key:") and any(win32api.GetAsyncKeyState(key) & 0x8000 for key in MODIFIERS):
                return False
            self.suppressed.add(trigger)
            self.events.put(("capture", capture, trigger))
            return True
        if trigger == "key:13" and self.game_enabled and win32api.GetAsyncKeyState(0x11) & 0x8000:
            if not any(win32api.GetAsyncKeyState(key) & 0x8000 for key in (0x10, 0x12, 0x5B, 0x5C)):
                self.suppressed.add(trigger)
                self.events.put(("chat", None, None))
                return True
        if self.active and trigger in {"key:27", "mouse:2"}:
            self.events.put(("cancel", self.active, None))
            self.active = None
            self.suppressed.add(trigger)
            return True
        if self.active and trigger == "mouse:1":
            self.suppressed.add(trigger)
            return True
        if self.active or trigger not in self.triggers:
            return False
        if trigger.startswith("key:") and any(win32api.GetAsyncKeyState(key) & 0x8000 for key in MODIFIERS):
            return False
        hwnd = win32gui.GetForegroundWindow()
        if not hwnd or win32process.GetWindowThreadProcessId(hwnd)[1] == os.getpid():
            return False
        self.active = WheelSession(trigger)
        self.suppressed.add(trigger)
        self.events.put(("press", self.active, hwnd))
        return True

    def _listen(self):
        user32 = ctypes.windll.user32
        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOK_PROC, wintypes.HINSTANCE, wintypes.DWORD]
        user32.SetWindowsHookExW.restype = wintypes.HANDLE
        user32.CallNextHookEx.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        user32.CallNextHookEx.restype = ctypes.c_ssize_t
        user32.UnhookWindowsHookEx.argtypes = [wintypes.HANDLE]
        user32.UnhookWindowsHookEx.restype = wintypes.BOOL
        kernel32 = ctypes.windll.kernel32
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE
        module = kernel32.GetModuleHandleW(None)

        @HOOK_PROC
        def keyboard_hook(code, message, data):
            try:
                if code == 0:
                    key = ctypes.cast(data, ctypes.POINTER(KeyboardHookData)).contents
                    pressed = message in (0x0100, 0x0104)
                    if self._handle_text_shortcut(key, pressed) or self._handle(f"key:{key.virtual_key}", pressed):
                        return 1
            except Exception:
                pass
            return user32.CallNextHookEx(None, code, message, data)

        @HOOK_PROC
        def mouse_hook(code, message, data):
            try:
                if code == 0 and (message in MOUSE_MESSAGES or message in (WM_XBUTTONDOWN, WM_XBUTTONUP)):
                    event = ctypes.cast(data, ctypes.POINTER(MouseHookData)).contents
                    if message in (WM_XBUTTONDOWN, WM_XBUTTONUP):
                        trigger = f"mouse:{3 + (event.mouse_data >> 16)}"
                        pressed = message == WM_XBUTTONDOWN
                    else:
                        trigger, pressed = MOUSE_MESSAGES[message]
                    if self._handle(trigger, pressed, (event.pt.x, event.pt.y)):
                        return 1
            except Exception:
                pass
            return user32.CallNextHookEx(None, code, message, data)

        hooks = []
        try:
            for hook_type, callback in ((WH_KEYBOARD_LL, keyboard_hook), (WH_MOUSE_LL, mouse_hook)):
                hook = user32.SetWindowsHookExW(hook_type, callback, module, 0)
                if not hook:
                    raise ctypes.WinError()
                hooks.append(hook)
            message = wintypes.MSG()
            user32.PeekMessageW(ctypes.byref(message), None, 0, 0, 0)
            self.thread_id = kernel32.GetCurrentThreadId()
            self.available = True
            while not self.closed.is_set() and user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(message))
                user32.DispatchMessageW(ctypes.byref(message))
        except OSError as exc:
            self.events.put(("error", None, str(exc)))
        finally:
            self.available = False
            self.thread_id = None
            for hook in hooks:
                user32.UnhookWindowsHookEx(hook)
