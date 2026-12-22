"""Windows backend on UI Automation.

Contract (see docs/ARCHITECTURE.md §4.1 for the reasoning):

* One private MTA thread owns every COM object: `IUIAutomation` (comtypes, UIAutomationCore), the
  event handlers and the cached tree. Public methods marshal onto it and return immutable values.
* `snapshot()` never walks the UIA tree on demand in steady state. A `CacheRequest` (ControlType, Name,
  AutomationId, BoundingRectangle, IsEnabled, IsOffscreen, HasKeyboardFocus, IsPassword,
  ToggleState, ExpandCollapseState + pattern availability, TreeScope_Subtree, control view) fetches
  the foreground window once; `StructureChanged`, `PropertyChanged` and `FocusChanged` events mark
  subtrees dirty and only those are re-fetched. Events are coalesced; each bumps the settle clock
  that `wait_settled` reads.
* `Node.id` = hex of the UIA RuntimeId; `Node.automation_id` = AutomationId. Value is fetched only
  after checking `IsPassword` (password nodes always have value None).
* Semantic actions: `invoke` -> InvokePattern / TogglePattern / SelectionItemPattern /
  ExpandCollapsePattern / LegacyIAccessible.DoDefaultAction, in that order; `set_value` ->
  ValuePattern.SetValue; `focus` -> SetFocus. Anything missing raises `ActionUnavailable`.
* Input: `insert_text` -> one `SendInput` batch of KEYEVENTF_UNICODE events (surrogate pairs split).
  Chromium multiline edits use UIA text selection and ValuePattern for line breaks, not Return
  shortcuts. The clipboard is never touched.
  `press`, `click`, `scroll` -> `SendInput`.
  Bboxes and clicks are in physical pixels relative to the foreground window.
* Kill switch: a physical stop key always cancels; physical pointer movement cancels only while
  armed. WH_KEYBOARD_LL / WH_MOUSE_LL ignore injected events. Never runs elevated; UIPI failures
  surface as `ActionUnavailable`.
"""
from __future__ import annotations

import ctypes as ct
import io
import os
import re
import struct
import sys
import threading
import time
from concurrent.futures import Future
from ctypes import wintypes as wt
from dataclasses import dataclass, replace
from pathlib import Path
from queue import Queue
from types import MappingProxyType
from urllib.parse import urlsplit

from flyboard import config
from flyboard.core.graph import Node, Rect, UIGraph
from flyboard.core.safety import CancelToken
from flyboard.core.system import SystemAction, SystemOp, SystemResult
from flyboard.platform.base import ActionUnavailable

# UIA ControlType programmatic names -> Flyboard roles.
ROLE_MAP = {
    "Window": "window", "Pane": "group", "Group": "group", "Custom": "group", "Button": "button",
    "SplitButton": "button", "Hyperlink": "link", "Edit": "textbox", "Document": "textbox",
    "CheckBox": "checkbox", "RadioButton": "radio", "ComboBox": "combobox", "List": "list",
    "ListItem": "listitem", "Menu": "menu", "MenuBar": "menu", "MenuItem": "menuitem",
    "Tab": "group", "TabItem": "tab", "Text": "text", "Image": "image", "Table": "table",
    "DataGrid": "table", "DataItem": "row", "Header": "row", "HeaderItem": "cell",
    "ToolBar": "toolbar", "StatusBar": "status", "Slider": "slider", "Tree": "list",
    "TreeItem": "listitem", "TitleBar": "group", "ScrollBar": "slider", "ProgressBar": "status",
    "ToolTip": "text", "Spinner": "slider",
}

# UI Automation identifiers from UIAutomationClient.h.
_CONTROL_TYPES = (
    "Button", "Calendar", "CheckBox", "ComboBox", "Edit", "Hyperlink", "Image", "ListItem",
    "List", "Menu", "MenuBar", "MenuItem", "ProgressBar", "RadioButton", "ScrollBar", "Slider",
    "Spinner", "StatusBar", "Tab", "TabItem", "Text", "ToolBar", "ToolTip", "Tree", "TreeItem",
    "Custom", "Group", "Thumb", "DataGrid", "DataItem", "Document", "SplitButton", "Window",
    "Pane", "Header", "HeaderItem", "Table", "TitleBar", "Separator", "SemanticZoom", "AppBar",
)
_RUNTIME, _BOUNDS, _TYPE, _NAME = 30000, 30001, 30003, 30005
_FOCUSED, _FOCUSABLE, _ENABLED, _AUTOMATION_ID = 30008, 30009, 30010, 30011
_PASSWORD, _OFFSCREEN = 30019, 30022
_CLASS, _NATIVE_HWND, _FRAMEWORK = 30012, 30020, 30024
_VALUE_VALUE, _READONLY, _EXPANDED, _SELECTED, _CHECKED = 30045, 30046, 30070, 30079, 30086
_LEGACY_DEFAULT_ACTION, _IS_DIALOG = 30100, 30174
_ARIA_PROPERTIES = 30102
_SCROLL_GEOMETRY = (30053, 30054, 30055, 30056)  # Scroll percentages and view sizes
_INVOKE = (10000, 30031, "Invoke")
_VALUE = (10002, 30043, "Value")
_EXPAND = (10005, 30028, "ExpandCollapse")
_SELECT = (10010, 30036, "SelectionItem")
_SCROLL = (10004, 30034, "Scroll")
_TEXT = (10014, 30040, "Text")
_TOGGLE = (10015, 30041, "Toggle")
_LEGACY = (10018, 30090, "LegacyIAccessible")
_INVOKE_PATTERNS = (_INVOKE, _TOGGLE, _SELECT, _EXPAND, _LEGACY)
_PROPERTIES = (
    _BOUNDS, _TYPE, _NAME, _FOCUSED, _FOCUSABLE, _ENABLED, _AUTOMATION_ID, _PASSWORD,
    _OFFSCREEN, _READONLY, _EXPANDED, _SELECTED, _CHECKED, _LEGACY_DEFAULT_ACTION, _IS_DIALOG,
    _CLASS, _NATIVE_HWND, _FRAMEWORK, _ARIA_PROPERTIES,
    *(prop for _, prop, _ in (*_INVOKE_PATTERNS, _TEXT, _VALUE, _SCROLL)),
)
_ELEMENT, _SUBTREE = 1, 7
_TEXT_START, _TEXT_END = 0, 1
_CHILD_ADDED = 0
_LAYOUT_INVALIDATED = 20008
_TEXT_CHANGED = 20015
_LIVE_REGION_CHANGED = 20024
_AUTOMATION_EVENTS = (_TEXT_CHANGED, _LAYOUT_INVALIDATED, _LIVE_REGION_CHANGED)
_CHROMIUM_INVOKE_RECHECK_SECONDS = 0.6
_EVENT_E_ALL_SUBSCRIBERS_FAILED = -2147220991
_WATCHED_PROPERTIES = (*_PROPERTIES, _VALUE_VALUE, *_SCROLL_GEOMETRY)

_KEYS = {
    "ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B,
    "cmd": 0x5B, "meta": 0x5B, "enter": 0x0D, "return": 0x0D, "esc": 0x1B,
    "escape": 0x1B, "tab": 0x09, "backspace": 0x08, "delete": 0x2E, "insert": 0x2D,
    "space": 0x20, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22, "pause": 0x13,
    **{f"f{i}": 0x6F + i for i in range(1, 25)},
}
_MOUSE_BUTTONS = {"left": (2, 4), "right": (8, 16), "middle": (32, 64)}
_MEDIA_KEYS = {"play_pause": 0xB3, "next": 0xB0, "previous": 0xB1}
_MOUSE_STOP_PX = 4


class _Mouse(ct.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("data", wt.DWORD),
                ("flags", wt.DWORD), ("time", wt.DWORD), ("extra", ct.c_size_t)]


class _Keyboard(ct.Structure):
    _fields_ = [("vk", wt.WORD), ("scan", wt.WORD), ("flags", wt.DWORD),
                ("time", wt.DWORD), ("extra", ct.c_size_t)]


class _InputData(ct.Union):
    _fields_ = [("mouse", _Mouse), ("keyboard", _Keyboard)]


class _Input(ct.Structure):
    _fields_ = [("type", wt.DWORD), ("data", _InputData)]


def _key(vk: int, up: bool = False, scan: int = 0, flags: int = 0) -> _Input:
    extended = 1 if vk in {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B} else 0
    return _Input(1, _InputData(keyboard=_Keyboard(vk, scan, flags | extended | (2 if up else 0))))


def _unicode_inputs(text: str) -> list[_Input]:
    batch = []
    for (unit,) in struct.iter_unpack("<H", text.replace("\r\n", "\n").encode("utf-16-le")):
        batch.extend((_key(0, scan=unit, flags=4), _key(0, up=True, scan=unit, flags=4)))
    return batch


def _mouse(flags: int, x: int = 0, y: int = 0, data: int = 0) -> _Input:
    return _Input(0, _InputData(mouse=_Mouse(x, y, data, flags)))


def _role(control_type: int) -> str:
    index = control_type - 50000
    return ROLE_MAP.get(_CONTROL_TYPES[index], "group") if 0 <= index < len(_CONTROL_TYPES) else "group"


def _runtime_id(element) -> str:
    return "_".join(f"{part & 0xFFFFFFFF:x}" for part in (element.GetCachedPropertyValue(_RUNTIME) or ()))


class _Win32:
    def __init__(self) -> None:
        self.user = ct.WinDLL("user32", use_last_error=True)
        self.kernel = ct.WinDLL("kernel32", use_last_error=True)
        self._bind(self.user, "SetProcessDpiAwarenessContext", wt.BOOL, wt.HANDLE)
        self._bind(self.user, "SetThreadDpiAwarenessContext", wt.HANDLE, wt.HANDLE)
        self._bind(self.user, "GetForegroundWindow", wt.HWND)
        self._bind(self.user, "GetWindowTextW", ct.c_int, wt.HWND, wt.LPWSTR, ct.c_int)
        self._bind(self.user, "IsWindow", wt.BOOL, wt.HWND)
        self._bind(self.user, "PostMessageW", wt.BOOL, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
        self._bind(self.user, "GetWindowThreadProcessId", wt.DWORD, wt.HWND, ct.POINTER(wt.DWORD))
        self._bind(self.user, "IsWindowVisible", wt.BOOL, wt.HWND)
        self._bind(self.user, "IsWindowEnabled", wt.BOOL, wt.HWND)
        self._bind(self.user, "IsIconic", wt.BOOL, wt.HWND)
        self._bind(self.user, "ShowWindowAsync", wt.BOOL, wt.HWND, ct.c_int)
        self._bind(self.user, "SetForegroundWindow", wt.BOOL, wt.HWND)
        self._bind(self.user, "GetClassNameW", ct.c_int, wt.HWND, wt.LPWSTR, ct.c_int)
        self._bind(self.user, "GetWindow", wt.HWND, wt.HWND, wt.UINT)
        self._bind(self.user, "GetAncestor", wt.HWND, wt.HWND, wt.UINT)
        self._bind(self.user, "FindWindowExW", wt.HWND, wt.HWND, wt.HWND, wt.LPCWSTR, wt.LPCWSTR)
        self._enum_callback = ct.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        self._bind(self.user, "EnumWindows", wt.BOOL, self._enum_callback, wt.LPARAM)
        self._bind(self.kernel, "OpenProcess", wt.HANDLE, wt.DWORD, wt.BOOL, wt.DWORD)
        self._bind(self.kernel, "QueryFullProcessImageNameW", wt.BOOL, wt.HANDLE, wt.DWORD,
                   wt.LPWSTR, ct.POINTER(wt.DWORD))
        self._bind(self.kernel, "CloseHandle", wt.BOOL, wt.HANDLE)
        self._bind(self.user, "GetCursorPos", wt.BOOL, ct.POINTER(wt.POINT))
        self._bind(self.user, "GetWindowRect", wt.BOOL, wt.HWND, ct.POINTER(wt.RECT))
        self._bind(self.user, "GetWindowLongW", wt.LONG, wt.HWND, ct.c_int)
        self._bind(self.user, "GetSystemMetrics", ct.c_int, ct.c_int)
        self._bind(self.user, "SendInput", wt.UINT, wt.UINT, ct.POINTER(_Input), ct.c_int)
        self._bind(self.user, "VkKeyScanW", ct.c_short, wt.WCHAR)
        self.user.SetProcessDpiAwarenessContext(-4)

    @staticmethod
    def _bind(dll, name, result, *args) -> None:
        method = getattr(dll, name)
        method.restype, method.argtypes = result, args

    def window(self) -> tuple[int, Rect]:
        hwnd, r = self.user.GetForegroundWindow(), wt.RECT()
        if not hwnd or not self.user.GetWindowRect(hwnd, ct.byref(r)):
            return 0, Rect(0, 0, 0, 0)
        return hwnd, Rect(r.left, r.top, r.right, r.bottom)

    def process_name(self, hwnd: int) -> str:
        if not hwnd:
            return ""
        pid = wt.DWORD()
        self.user.GetWindowThreadProcessId(hwnd, ct.byref(pid))
        handle = self.kernel.OpenProcess(0x1000, False, pid.value)
        if not handle:
            return ""
        try:
            size = wt.DWORD(32768)
            path = ct.create_unicode_buffer(size.value)
            if self.kernel.QueryFullProcessImageNameW(handle, 0, path, ct.byref(size)):
                return Path(path.value).name.casefold()
        finally:
            self.kernel.CloseHandle(handle)
        return ""

    def title(self, hwnd: int) -> str:
        name = ct.create_unicode_buffer(1024)
        return name.value if self.user.GetWindowTextW(hwnd, name, len(name)) else ""

    def window_class(self, hwnd: int) -> str:
        name = ct.create_unicode_buffer(128)
        return name.value if hwnd and self.user.GetClassNameW(hwnd, name, len(name)) else ""

    def root_owner(self, hwnd: int) -> int:
        return self.user.GetAncestor(hwnd, 3) if hwnd else None  # GA_ROOTOWNER

    def is_app_window(self, hwnd: int, executable: str = "") -> bool:
        if not hwnd or not self.user.IsWindowVisible(hwnd):
            return False
        if self.user.GetWindow(hwnd, 4):  # GW_OWNER
            if not executable or not self.user.IsWindowEnabled(hwnd):
                return False
            hwnd = self.root_owner(hwnd)
            if not hwnd:
                return False
        process = self.process_name(hwnd)
        if executable and process != executable:
            return False
        kind = self.window_class(hwnd)
        if process == "explorer.exe":
            return kind in {"CabinetWClass", "ExploreWClass"}
        return bool(kind)

    def hosts_settings(self, hwnd: int) -> bool:
        if self.process_name(hwnd) == "systemsettings.exe":
            return True
        if self.window_class(hwnd) != "ApplicationFrameWindow" or self.process_name(hwnd) != "applicationframehost.exe":
            return False
        child = None
        while child := self.user.FindWindowExW(hwnd, child, "Windows.UI.Core.CoreWindow", None):
            if self.process_name(child) == "systemsettings.exe":
                return True
        return False

    def app_windows(self, executable: str) -> list[int]:
        """Return matching top-level windows in foreground-to-background order."""
        matches = []

        @self._enum_callback
        def collect(hwnd, _):
            if self.process_name(hwnd) == executable and self.is_app_window(hwnd):
                matches.append(hwnd)
            return True

        self.user.EnumWindows(collect, 0)
        return matches

    def named_windows(self) -> list[tuple[int, str]]:
        matches = []

        @self._enum_callback
        def collect(hwnd, _):
            if self.is_app_window(hwnd) and (title := self.title(hwnd)):
                matches.append((hwnd, title))
            return True

        self.user.EnumWindows(collect, 0)
        return matches

    def request_close(self, hwnd: int) -> bool:
        return bool(self.user.PostMessageW(hwnd, 0x0010, 0, 0))

    def activate(self, hwnd: int) -> None:
        if self.user.IsIconic(hwnd):
            self.user.ShowWindowAsync(hwnd, 9)  # SW_RESTORE
        if not self.user.SetForegroundWindow(hwnd) and self.user.GetForegroundWindow() != hwnd:
            try:
                self.send([_key(0x12), _key(0x12, up=True)])  # VK_MENU
            except ActionUnavailable:
                return
            self.user.SetForegroundWindow(hwnd)

    def send(self, batch: list[_Input]) -> None:
        if batch and self.user.SendInput(len(batch), (_Input * len(batch))(*batch), ct.sizeof(_Input)) != len(batch):
            raise ActionUnavailable("SendInput was blocked or incomplete (possibly UIPI)")

    def cursor(self) -> tuple[int, int] | None:
        point = wt.POINT()
        return (point.x, point.y) if self.user.GetCursorPos(ct.byref(point)) else None

    def move(self, x: int, y: int) -> _Input:
        left, top, width, height = (self.user.GetSystemMetrics(i) for i in (76, 77, 78, 79))
        if not (left <= x < left + width and top <= y < top + height):
            raise ActionUnavailable("point outside the virtual desktop")
        return _mouse(0xC001, ((x - left) * 65536 + width - 1) // width,
                      ((y - top) * 65536 + height - 1) // height)

    def multiline_edit(self, hwnd: int) -> bool:
        return bool(self.user.GetWindowLongW(hwnd, -16) & 0x4)  # GWL_STYLE, ES_MULTILINE


class _Hooks:
    def __init__(self, win: _Win32, cancel: CancelToken, stop_key: int) -> None:
        self.win, self.cancel, self.stop_key = win, cancel, stop_key
        self.last_cancel = None
        self._lock = threading.Lock()
        self._armed = False
        self._anchor = None
        self.ready = Future()
        self.thread = threading.Thread(target=self._run, name="Flyboard input hooks", daemon=True)
        self.thread.start()
        self.thread_id = self.ready.result()

    def arm(self, active: bool) -> None:
        with self._lock:
            self._anchor = self.win.cursor() if active else None
            self._armed = active

    def _stop(self, source: str, tick: int) -> None:
        self.cancel.cancel()
        self.last_cancel = source, (self.win.kernel.GetTickCount() - tick) & 0xFFFFFFFF

    def _keyboard(self, vk: int, flags: int, tick: int) -> None:
        if vk == self.stop_key and not flags & 0x10:
            self._stop("keyboard", tick)

    def _mouse(self, x: int, y: int, flags: int, tick: int) -> None:
        with self._lock:
            if not self._armed:
                return
            if flags & 1 or self._anchor is None:
                self._anchor = (x, y)
                return
            previous_x, previous_y = self._anchor
            if max(abs(x - previous_x), abs(y - previous_y)) >= _MOUSE_STOP_PX:
                self._stop("mouse", tick)

    def _run(self) -> None:
        try:
            self._pump()
        except Exception as exc:
            if not self.ready.done():
                self.ready.set_exception(exc)
            else:
                raise

    def _pump(self) -> None:
        win = self.win
        user, kernel = win.user, win.kernel
        callback = ct.WINFUNCTYPE(ct.c_ssize_t, ct.c_int, wt.WPARAM, wt.LPARAM)
        win._bind(user, "SetWindowsHookExW", wt.HANDLE, ct.c_int, callback, wt.HMODULE, wt.DWORD)
        win._bind(user, "CallNextHookEx", ct.c_ssize_t, wt.HANDLE, ct.c_int, wt.WPARAM, wt.LPARAM)
        win._bind(user, "UnhookWindowsHookEx", wt.BOOL, wt.HANDLE)
        win._bind(user, "PeekMessageW", wt.BOOL, ct.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT, wt.UINT)
        win._bind(user, "GetMessageW", ct.c_int, ct.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT)
        win._bind(user, "PostThreadMessageW", wt.BOOL, wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM)
        win._bind(kernel, "GetCurrentThreadId", wt.DWORD)
        win._bind(kernel, "GetModuleHandleW", wt.HMODULE, wt.LPCWSTR)
        win._bind(kernel, "GetTickCount", wt.DWORD)

        @callback
        def keyboard(code, message, address):
            if code == 0 and message in (0x100, 0x104):
                vk, _, flags, tick = ct.cast(address, ct.POINTER(wt.DWORD * 4)).contents
                self._keyboard(vk, flags, tick)
            return user.CallNextHookEx(None, code, message, address)

        @callback
        def mouse(code, message, address):
            if code == 0 and message == 0x200:
                x, y, _, flags, tick = ct.cast(address, ct.POINTER(wt.DWORD * 5)).contents
                self._mouse(ct.c_int32(x).value, ct.c_int32(y).value, flags, tick)
            return user.CallNextHookEx(None, code, message, address)

        msg = wt.MSG()
        user.PeekMessageW(ct.byref(msg), None, 0, 0, 0)
        module = kernel.GetModuleHandleW(None)
        handles = []
        try:
            for kind, handler in ((13, keyboard), (14, mouse)):
                handle = user.SetWindowsHookExW(kind, handler, module, 0)
                if not handle:
                    raise ct.WinError(ct.get_last_error())
                handles.append(handle)
            self.ready.set_result(kernel.GetCurrentThreadId())
            while user.GetMessageW(ct.byref(msg), None, 0, 0) > 0:
                pass
        finally:
            for handle in handles:
                user.UnhookWindowsHookEx(handle)

    def close(self) -> None:
        self.win.user.PostThreadMessageW(self.thread_id, 0x12, 0, 0)
        self.thread.join()


class _Events:
    def __init__(self) -> None:
        self.condition = threading.Condition()
        self.dirty: dict[str, bool] = {}
        self.focus = False
        self.last = time.perf_counter()

    def mark(self, node_id: str | None = None, *, subtree: bool = False, focus: bool = False) -> None:
        with self.condition:
            if node_id is not None:
                self.dirty[node_id] = subtree or self.dirty.get(node_id, False)
            self.focus |= focus
            self.last = time.perf_counter()
            self.condition.notify_all()

    def take(self) -> tuple[dict[str, bool], bool]:
        with self.condition:
            changes = self.dirty, self.focus
            self.dirty, self.focus = {}, False
            return changes

    def wait(self, quiet_ms: int, timeout_ms: int, cancel: CancelToken) -> bool:
        deadline = time.perf_counter() + timeout_ms / 1000
        with self.condition:
            while not cancel.cancelled:
                now = time.perf_counter()
                quiet = self.last + quiet_ms / 1000 - now
                if quiet <= 0:
                    return True
                if now >= deadline:
                    break
                self.condition.wait(min(quiet, deadline - now, 0.02))
        return False


@dataclass
class _Entry:
    node: Node
    element: object
    children: tuple[str, ...]


class _Tree:
    def __init__(self, win: _Win32, events: _Events, client, uia, com_error, com_object) -> None:
        self.win, self.events, self.uia, self.com_error = win, events, uia, com_error
        self.api = client.CreateObject(uia.CUIAutomation, interface=uia.IUIAutomation)
        self.element_cache = self._cache(_ELEMENT)
        self.subtree_cache = self._cache(_SUBTREE)
        self.event_cache = self.api.CreateCacheRequest()
        self.event_cache.AddProperty(_RUNTIME)
        self.hwnd, self.bounds = 0, Rect(0, 0, 0, 0)
        self.entries: dict[str, _Entry] = {}
        self.root = self.focused = self.watched = None
        self.invoke_rechecks: dict[str, float] = {}
        self.graph = UIGraph(MappingProxyType({}))
        events = self.events

        def mark(sender, subtree=False):
            try:
                node_id = _runtime_id(sender)
            except (com_error, TypeError):
                node_id = ""
            events.mark(node_id, subtree=subtree or not node_id)

        class Structure(com_object):
            _com_interfaces_ = (uia.IUIAutomationStructureChangedEventHandler,)

            def HandleStructureChangedEvent(self, sender, change, runtime_id):
                # A new child has no cached parent; the other events identify the changed parent.
                if change == _CHILD_ADDED:
                    events.mark("", subtree=True)
                else:
                    mark(sender, subtree=True)
                return 0

        class Property(com_object):
            _com_interfaces_ = (uia.IUIAutomationPropertyChangedEventHandler,)

            def HandlePropertyChangedEvent(self, sender, prop, value):
                # The callback's by-value VARIANT borrows its payload from UIA.
                value.vt = 0
                mark(sender, subtree=prop == _OFFSCREEN or prop in _SCROLL_GEOMETRY)
                return 0

        class Focus(com_object):
            _com_interfaces_ = (uia.IUIAutomationFocusChangedEventHandler,)

            def HandleFocusChangedEvent(self, sender):
                events.mark(focus=True)
                return 0

        class Automation(com_object):
            _com_interfaces_ = (uia.IUIAutomationEventHandler,)

            def HandleAutomationEvent(self, sender, event_id):
                mark(sender, subtree=event_id in {_LAYOUT_INVALIDATED, _LIVE_REGION_CHANGED})
                return 0

        self.structure = Structure().QueryInterface(uia.IUIAutomationStructureChangedEventHandler)
        self.property = Property().QueryInterface(uia.IUIAutomationPropertyChangedEventHandler)
        self.focus = Focus().QueryInterface(uia.IUIAutomationFocusChangedEventHandler)
        self.automation = Automation().QueryInterface(uia.IUIAutomationEventHandler)
        self.api.AddFocusChangedEventHandler(self.event_cache, self.focus)

    def _cache(self, scope):
        cache = self.api.CreateCacheRequest()
        cache.TreeScope = scope
        cache.TreeFilter = self.api.ControlViewCondition
        for prop in (_RUNTIME, *_PROPERTIES):
            cache.AddProperty(prop)
        for pattern, _, _ in (*_INVOKE_PATTERNS, _TEXT, _VALUE):
            cache.AddPattern(pattern)
        return cache

    def _typed_pattern(self, element, definition):
        pattern, _, name = definition
        obj = element.GetCachedPattern(pattern)
        return obj.QueryInterface(getattr(self.uia, f"IUIAutomation{name}Pattern")) if obj else None

    def _node(self, element, node_id: str, parent: str | None) -> Node:
        prop = element.GetCachedPropertyValue
        kind = prop(_TYPE)
        role = "dialog" if prop(_IS_DIALOG) is True else _role(kind)
        states, actions = set(), set()
        for prop_id, state in (
            (_FOCUSED, "focused"), (_PASSWORD, "password"), (_OFFSCREEN, "offscreen"), (_SELECTED, "selected"),
        ):
            if prop(prop_id) is True:
                states.add(state)
        if prop(_CHECKED) == 1:
            states.add("checked")
        if prop(_EXPANDED) in (1, 2):
            states.add("expanded")
        if not prop(_ENABLED):
            states.add("disabled")
        else:
            if prop(_FOCUSABLE):
                actions.add("focus")
            if any(prop(available) is True for _, available, _ in _INVOKE_PATTERNS[:-1]) or (
                prop(_LEGACY[1]) is True and isinstance(prop(_LEGACY_DEFAULT_ACTION), str)
                and prop(_LEGACY_DEFAULT_ACTION)
            ):
                actions.add("invoke")
            if prop(_TOGGLE[1]) is True:
                actions.add("toggle")
            if prop(_SCROLL[1]) is True:
                actions.add("scroll")
        value = None
        has_value = prop(_VALUE[1]) is True
        automation_id = prop(_AUTOMATION_ID) or ""
        gecko_urlbar = role == "combobox" and automation_id == "urlbar-input" and prop(_FRAMEWORK) == "Gecko"
        if (role == "textbox" or gecko_urlbar) and has_value and "disabled" not in states and not prop(_READONLY):
            states.add("editable")
            if role == "textbox":
                actions.add("set_value")
        if "password" not in states:
            try:
                if has_value:
                    value = element.GetCurrentPropertyValue(_VALUE_VALUE)
                if role == "textbox" and (kind == 50030 or "focused" in states) and prop(_TEXT[1]) is True:
                    document = self._typed_pattern(element, _TEXT).DocumentRange
                    writable = document.GetAttributeValue(40015) is False  # UIA_IsReadOnlyAttributeId
                    if writable or "editable" in states:
                        if writable and "disabled" not in states:
                            states.add("editable")
                        if kind == 50030:
                            states.add("multiline")
                        if value is None:
                            value = document.GetText(-1)
            except (self.com_error, AttributeError):
                pass
        if "editable" in states and kind == 50004:
            framework = prop(_FRAMEWORK)
            chromium = framework == "Chrome" and "multiline=true" in (prop(_ARIA_PROPERTIES) or "").split(";")
            win32 = (framework == "Win32" and prop(_CLASS) == "Edit"
                     and isinstance(hwnd := prop(_NATIVE_HWND), int) and hwnd and self.win.multiline_edit(hwnd))
            if chromium or win32:
                states.add("multiline")
        raw = element.CachedBoundingRectangle
        left, top = self.bounds[:2]
        bbox = Rect(raw.left - left, raw.top - top, raw.right - left, raw.bottom - top)
        return Node(node_id, role, prop(_NAME) or "", bbox, parent, value, frozenset(states),
                    frozenset(actions), automation_id)

    def _read(self, element, parent: str | None, dest: dict[str, _Entry], fallback: str = "") -> str:
        node_id = _runtime_id(element) or fallback
        if not node_id:
            raise ActionUnavailable("UIA element lost its runtime ID")
        node = self._node(element, node_id, parent)
        children = element.GetCachedChildren()
        child_ids = tuple(self._read(children.GetElement(i), node_id, dest, f"path:{node_id}/{i}")
                          for i in range(children.Length)) if children else ()
        dest[node_id] = _Entry(node, element, child_ids)
        return node_id

    def _remove(self, node_id: str) -> None:
        for child in self.entries.pop(node_id).children:
            self._remove(child)

    def _watch(self, element) -> None:
        self.api.AddStructureChangedEventHandler(element, _SUBTREE, self.event_cache, self.structure)
        props = (ct.c_int * len(_WATCHED_PROPERTIES))(*_WATCHED_PROPERTIES)
        self.api.AddPropertyChangedEventHandlerNativeArray(
            element, _SUBTREE, self.event_cache, self.property, props, len(props))
        for event in _AUTOMATION_EVENTS:
            self.api.AddAutomationEventHandler(event, element, _SUBTREE, self.event_cache, self.automation)

    def _unwatch(self, element) -> None:
        self.api.RemoveStructureChangedEventHandler(element, self.structure)
        self.api.RemovePropertyChangedEventHandler(element, self.property)
        for event in _AUTOMATION_EVENTS:
            self.api.RemoveAutomationEventHandler(event, element, self.automation)

    def _invalidate(self) -> None:
        watched, self.watched = self.watched, None
        self.entries, self.root, self.focused = {}, None, None
        self.invoke_rechecks.clear()
        if watched is not None:
            try:
                self._unwatch(watched)
            except self.com_error:
                self.api.RemoveAllEventHandlers()
                self.api.AddFocusChangedEventHandler(self.event_cache, self.focus)

    def _rebuild(self, hwnd: int, bounds: Rect) -> None:
        different = hwnd != self.hwnd or self.watched is None
        if different:
            self._invalidate()
        self.bounds = bounds
        if hwnd:
            element = self.api.ElementFromHandle(hwnd)
            if different:
                try:
                    self._watch(element)
                except self.com_error:
                    self.api.RemoveAllEventHandlers()
                    self.api.AddFocusChangedEventHandler(self.event_cache, self.focus)
                    raise
                self.watched = element
            entries = {}
            self.root = self._read(element.BuildUpdatedCache(self.subtree_cache), None, entries, f"path:hwnd:{hwnd}")
            self.entries = entries
        self.hwnd = hwnd

    def _refresh(self, node_id: str, subtree: bool) -> None:
        entry = self.entries[node_id]
        if subtree:
            fresh = {}
            element = entry.element.BuildUpdatedCache(self.subtree_cache)
            if node_id.startswith("path:"):
                new_id = self._read(element, entry.node.parent, fresh, node_id)
            else:
                new_id = self._read(element, entry.node.parent, fresh)
            if new_id != node_id:
                raise ActionUnavailable("UIA element changed identity")
            self._remove(node_id)
            self.entries.update(fresh)
        else:
            element = entry.element.BuildUpdatedCache(self.element_cache)
            self.entries[node_id] = _Entry(self._node(element, node_id, entry.node.parent), element, entry.children)

    def _focus_id(self) -> str:
        try:
            element = self.api.GetFocusedElementBuildCache(self.event_cache)
            return _runtime_id(element) if element else ""
        except self.com_error as exc:
            if exc.args[:1] == (_EVENT_E_ALL_SUBSCRIBERS_FAILED,):
                raise
            return ""

    def _publish(self, focus_id: str) -> UIGraph:
        ordered = {}

        def visit(node_id):
            entry = self.entries[node_id]
            ordered[node_id] = entry.node
            for child in entry.children:
                visit(child)

        if self.root:
            visit(self.root)
        if focus_id in ordered:
            for node_id, node in ordered.items():
                states = node.states | {"focused"} if node_id == focus_id else node.states - {"focused"}
                if states != node.states:
                    ordered[node_id] = replace(node, states=states)
        left, top, right, bottom = self.bounds
        self.graph = UIGraph(MappingProxyType(ordered), (right - left, bottom - top), self.graph.epoch + 1, focus_id)
        self.focused = self.graph.focused
        return self.graph

    def snapshot(self) -> UIGraph:
        try:
            return self._snapshot()
        except self.com_error as exc:
            if exc.args[:1] != (_EVENT_E_ALL_SUBSCRIBERS_FAILED,):
                raise
            self._invalidate()
        return self._snapshot()

    def _snapshot(self) -> UIGraph:
        hwnd, bounds = self.win.window()
        dirty, focus = self.events.take()
        if hwnd != self.hwnd or bounds != self.bounds or (hwnd and not self.root):
            self._rebuild(hwnd, bounds)
            return self._publish(self._focus_id() if hwnd else "")
        now = time.perf_counter()
        for doc_id, deadline in tuple(self.invoke_rechecks.items()):
            if now >= deadline or doc_id not in self.entries:
                del self.invoke_rechecks[doc_id]
                if doc_id in self.entries:
                    dirty[doc_id] = True
        if not self.root or not (dirty or focus):
            return self.graph
        focus_id = self.graph.focus_id
        if focus:
            if self.focused:
                dirty.setdefault(self.focused.id, False)
            focus_id = self._focus_id()
            dirty.setdefault(focus_id, not focus_id or focus_id not in self.entries)
        rebuild = False
        for node_id, subtree in dirty.items():
            if node_id not in self.entries:
                rebuild |= subtree
                continue
            parent = self.entries[node_id].node.parent
            while parent and not dirty.get(parent):
                parent = self.entries[parent].node.parent
            if parent:
                continue
            try:
                self._refresh(node_id, subtree)
            except (self.com_error, ActionUnavailable) as exc:
                if isinstance(exc, self.com_error) and exc.args[:1] == (_EVENT_E_ALL_SUBSCRIBERS_FAILED,):
                    raise
                if node_id == self.root:
                    rebuild = True
                else:
                    try:
                        self._refresh(self.entries[node_id].node.parent, True)
                    except (self.com_error, ActionUnavailable) as parent_error:
                        if (isinstance(parent_error, self.com_error)
                                and parent_error.args[:1] == (_EVENT_E_ALL_SUBSCRIBERS_FAILED,)):
                            raise
                        rebuild = True
        if rebuild:
            self._rebuild(hwnd, bounds)
        return self._publish(focus_id)

    def act(self, action: str, node: Node, text: str | None = None) -> bool | None:
        if self.win.window()[0] != self.hwnd or node.id not in self.entries:
            raise ActionUnavailable(f"stale UIA node {node.id}")
        element = self.entries[node.id].element
        try:
            if action == "focus":
                element.SetFocus()
            elif action in {"system_toggle", "system_toggle_state"}:
                pattern = self._typed_pattern(element, _TOGGLE)
                if not pattern:
                    raise ActionUnavailable("UIA TogglePattern is unavailable")
                if action == "system_toggle_state":
                    state = pattern.CurrentToggleState
                    return bool(state) if state in (0, 1) else None
                pattern.Toggle()
            elif action == "set_value":
                pattern = self._typed_pattern(element, _VALUE)
                if not pattern or pattern.CurrentIsReadOnly:
                    raise ActionUnavailable("UIA ValuePattern is not writable")
                pattern.SetValue(text)
            elif action == "insert_multiline":
                inserted = self._insert_multiline(element, text)
                if inserted:
                    self.events.mark(node.id)
                return inserted
            else:
                for definition in _INVOKE_PATTERNS:
                    if element.GetCachedPropertyValue(definition[1]) is not True:
                        continue
                    pattern = self._typed_pattern(element, definition)
                    if not pattern:
                        continue
                    if definition == _EXPAND:
                        operation = pattern.Collapse if pattern.CurrentExpandCollapseState in (1, 2) else pattern.Expand
                    else:
                        operation = getattr(pattern, {
                            _INVOKE: "Invoke", _TOGGLE: "Toggle", _SELECT: "Select", _LEGACY: "DoDefaultAction",
                        }[definition])
                    document = self._chromium_document(node) if definition == _INVOKE else None
                    operation()
                    if document:
                        # Chromium can change a document without notifying UIA.
                        self.invoke_rechecks[document] = time.perf_counter() + _CHROMIUM_INVOKE_RECHECK_SECONDS
                    break
                else:
                    raise ActionUnavailable("UIA element has no invocation pattern")
        except self.com_error as exc:
            raise ActionUnavailable(f"UIA {action} failed for {node.id}") from exc
        self.events.mark(node.id, focus=action == "focus")
        return None

    def _chromium_document(self, node: Node) -> str | None:
        parent = node.parent
        while parent:
            entry = self.entries[parent]
            try:
                prop = entry.element.GetCachedPropertyValue
                if prop(_TYPE) == 50030 and prop(_FRAMEWORK) == "Chrome":
                    return parent
            except self.com_error:
                return None
            parent = entry.node.parent
        return None

    def _insert_multiline(self, element, text: str) -> bool:
        if element.GetCachedPropertyValue(_FRAMEWORK) != "Chrome":
            return False
        if not element.CurrentHasKeyboardFocus:
            raise ActionUnavailable("focused UIA element changed before insertion")
        value = self._typed_pattern(element, _VALUE)
        pattern = self._typed_pattern(element, _TEXT)
        if not value or value.CurrentIsReadOnly or not pattern:
            raise ActionUnavailable("UIA multiline textbox has no writable selection")
        selection = pattern.GetSelection()
        if selection.Length != 1:
            raise ActionUnavailable("expected one UIA text selection")
        prefix = suffix = ""
        current = value.CurrentValue
        if current:
            selected = selection.GetElement(0)
            left, right = pattern.DocumentRange, pattern.DocumentRange
            left.MoveEndpointByRange(_TEXT_END, selected, _TEXT_START)
            right.MoveEndpointByRange(_TEXT_START, selected, _TEXT_END)
            prefix, suffix = left.GetText(-1), right.GetText(-1)
            if prefix + selected.GetText(-1) + suffix != current:
                raise ActionUnavailable("UIA selection does not match the textbox value")
        replacement = prefix + text.replace("\r\n", "\n").replace("\r", "\n")
        updated = replacement + suffix
        value.SetValue(updated)
        if suffix:
            deadline = time.perf_counter() + 0.25
            while time.perf_counter() < deadline:
                document = pattern.DocumentRange
                if document.GetText(-1) == updated:
                    caret = document.FindText(suffix, True, False)
                    if caret:
                        caret.MoveEndpointByRange(_TEXT_END, caret, _TEXT_START)
                        caret.Select()
                        break
                time.sleep(0.005)
        return True

    def close(self) -> None:
        self.api.RemoveAllEventHandlers()
        self.entries.clear()


class UIAPlatform:
    name = "windows"

    def __init__(self, *, cancel: CancelToken | None = None) -> None:
        if sys.platform != "win32":
            raise RuntimeError("UIAPlatform requires Windows")
        stop_key = _KEYS[config.STOP]
        try:
            import comtypes
        except ImportError as exc:
            raise RuntimeError("UIAPlatform requires the windows extra: python -m pip install 'flyboard[windows]'") from exc
        self.cancel = cancel or CancelToken()
        self._win, self._events = _Win32(), _Events()
        self._previous_dpi = self._win.user.SetThreadDpiAwarenessContext(-4)
        self._requests = Queue()
        self._ready = Future()
        self._closed = False
        self._hwnd = None
        self._bounds = None
        self._worker = threading.Thread(target=self._run, args=(comtypes,), name="Flyboard UIA MTA", daemon=True)
        self._worker.start()
        try:
            self._ready.result()
            self._hooks = _Hooks(self._win, self.cancel, stop_key)
        except Exception:
            self._requests.put(None)
            self._worker.join()
            self._restore_dpi()
            raise

    def _run(self, comtypes) -> None:
        try:
            self._win.user.SetThreadDpiAwarenessContext(-4)
            comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
            try:
                from comtypes import client

                uia = client.GetModule(str(Path(os.environ["SystemRoot"]) / "System32" / "UIAutomationCore.dll"))
                tree = _Tree(self._win, self._events, client, uia, comtypes.COMError, comtypes.COMObject)
                self._ready.set_result(None)
                try:
                    while (request := self._requests.get()) is not None:
                        operation, args, future = request
                        try:
                            if operation == "snapshot":
                                result = tree.snapshot(), tree.hwnd, tree.bounds
                            else:
                                result = tree.act(*args)
                        except Exception as exc:  # noqa: BLE001 - result is re-raised on the caller
                            future.set_exception(exc.with_traceback(None))
                        else:
                            future.set_result(result)
                finally:
                    tree.close()
                    del tree
            finally:
                comtypes.CoUninitialize()
        except Exception as exc:
            if not self._ready.done():
                self._ready.set_exception(exc.with_traceback(None))
            else:
                raise

    def _call(self, operation: str, *args):
        if self._closed:
            raise RuntimeError("UIAPlatform is closed")
        future = Future()
        self._requests.put((operation, args, future))
        return future.result()

    def snapshot(self) -> UIGraph:
        graph, self._hwnd, self._bounds = self._call("snapshot")
        return graph

    def app_context(self) -> tuple[int, str, str]:
        hwnd, _ = self._win.window()
        return hwnd, self._win.process_name(hwnd) or "", self._win.title(hwnd)

    def wait_settled(self, quiet_ms: int = 30, timeout_ms: int = 1500) -> bool:
        return self._events.wait(quiet_ms, timeout_ms, self.cancel)

    def _window(self) -> Rect:
        if self._closed:
            raise RuntimeError("UIAPlatform is closed")
        hwnd, bounds = self._win.window()
        if not hwnd or (self._hwnd is not None and (hwnd, bounds) != (self._hwnd, self._bounds)):
            raise ActionUnavailable("foreground window changed since snapshot")
        return bounds

    def screenshot(self, region: Rect | None = None) -> bytes:
        from PIL import ImageGrab

        left, top, right, bottom = self._window()
        bounds = (left, top, right, bottom) if region is None else (
            left + region.left, top + region.top, left + region.right, top + region.bottom,
        )
        with ImageGrab.grab(bbox=bounds, all_screens=True) as image, io.BytesIO() as out:
            image.save(out, format="PNG")
            return out.getvalue()

    def open(self, target: str) -> None:
        if self._closed:
            raise RuntimeError("UIAPlatform is closed")
        app = {"notepad": "notepad.exe", "bloco de notas": "notepad.exe", "edge": "microsoft-edge:",
               "microsoft edge": "microsoft-edge:"}.get(target.casefold())
        if app is None and urlsplit(target).scheme in {"http", "https", "file"}:
            app = target
        if app is None:
            raise ActionUnavailable(f"unknown app {target!r}")
        try:
            os.startfile(app)
        except OSError as exc:
            raise ActionUnavailable(f"could not open {target!r}") from exc
        self._events.mark()

    def invoke(self, node: Node) -> None:
        self._call("act", "invoke", node)

    def prepare_close_window(self, title: str):
        from flyboard.platform.windows_navigation import prepare_close_window

        return prepare_close_window(self, title)

    def system_action(self, action: SystemAction) -> SystemResult:
        if action.op in {SystemOp.SWITCH_TAB, SystemOp.CLOSE_TAB, SystemOp.CYCLE_TAB,
                         SystemOp.SWITCH_WINDOW, SystemOp.CLOSE_WINDOW}:
            from flyboard.platform.windows_navigation import navigate

            return navigate(self, action)
        if action.op is SystemOp.VOLUME:
            from flyboard.platform.windows_system import volume

            return volume(action.value)
        if action.op is SystemOp.MEDIA:
            from flyboard.platform.windows_system import media

            vk = _MEDIA_KEYS.get(str(action.value), _MEDIA_KEYS["play_pause"])
            return media(self.cancel, str(action.value), lambda: self._send([_key(vk), _key(vk, up=True)]))
        if action.op in {SystemOp.OPEN_APP, SystemOp.FOCUS_APP}:
            from flyboard.platform.windows_system import app_action

            return app_action(self, str(action.value), action.op is SystemOp.OPEN_APP)
        if action.op in {SystemOp.SEARCH, SystemOp.SEARCH_START, SystemOp.SEARCH_EXPLORER, SystemOp.SEARCH_BROWSER}:
            from flyboard.platform.windows_system import BROWSER_PROCESSES, search, search_browser, search_explorer

            handler = {SystemOp.SEARCH_EXPLORER: search_explorer, SystemOp.SEARCH_BROWSER: search_browser}.get(
                action.op, search)
            if action.op is SystemOp.SEARCH and self._win.process_name(self._win.window()[0]) in BROWSER_PROCESSES:
                handler = search_browser
            return handler(self, str(action.value))
        if action.op in {SystemOp.OPEN_SITE, SystemOp.APP_SEARCH}:
            from flyboard.platform.windows_system import search_app, search_browser

            if action.op is SystemOp.APP_SEARCH:
                return search_app(self, str(action.value))
            return search_browser(self, str(action.value), site=True)
        if action.op in {SystemOp.SETTINGS, SystemOp.WIFI, SystemOp.WIFI_CONNECT, SystemOp.AIRPLANE}:
            from flyboard.platform import windows_system

            if action.op is SystemOp.SETTINGS:
                return windows_system.settings(self, str(action.value))
            if action.op is SystemOp.WIFI:
                return windows_system.wifi(self, action.value == "on")
            if action.op is SystemOp.WIFI_CONNECT:
                return windows_system.wifi_connect(self, str(action.value))
            return windows_system.airplane(self, action.value == "on")
        return SystemResult.UNAVAILABLE

    def set_value(self, node: Node, text: str) -> None:
        self._call("act", "set_value", node, text)

    def focus(self, node: Node) -> None:
        self._call("act", "focus", node)

    def _send(self, batch: list[_Input]) -> None:
        self._window()
        self.cancel.check()
        self._win.send(batch)
        self._events.mark(focus=True)

    def insert_text(self, text: str) -> None:
        if "\n" in text or "\r" in text:
            node = self.snapshot().focused
            if node and {"editable", "multiline"} <= node.states and "set_value" in node.actions:
                self._window()
                self.cancel.check()
                if self._call("act", "insert_multiline", node, text):
                    return
        self._send(_unicode_inputs(text))

    def press(self, keys: str) -> None:
        codes = []
        for key in keys.lower().split("+"):
            if key in _KEYS:
                codes.append(_KEYS[key])
            elif re.fullmatch("[a-z0-9]", key):
                codes.append(ord(key.upper()))
            elif len(key) == 1 and (code := self._win.user.VkKeyScanW(key)) != -1:
                codes.extend(vk for bit, vk in ((1, 0x10), (2, 0x11), (4, 0x12)) if code >> 8 & bit)
                codes.append(code & 255)
            else:
                raise ActionUnavailable(f"unknown key {key!r}")
        codes = list(dict.fromkeys(codes))
        self._send([*(_key(vk) for vk in codes), *(_key(vk, up=True) for vk in reversed(codes))])

    def click(self, x: int, y: int, button: str = "left", count: int = 1) -> None:
        if button not in _MOUSE_BUTTONS or count < 1:
            raise ActionUnavailable("invalid mouse button or click count")
        left, top = self._window()[:2]
        down, up = _MOUSE_BUTTONS[button]
        self._send([self._win.move(left + x, top + y), *([_mouse(down), _mouse(up)] * count)])

    def scroll(self, x: int, y: int, dy: int) -> None:
        left, top = self._window()[:2]
        self._send([self._win.move(left + x, top + y), _mouse(0x800, data=-dy)])

    def arm(self, active: bool) -> None:
        self._hooks.arm(active)

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._hooks.close()
            self._requests.put(None)
            self._worker.join()
            self._restore_dpi()

    def _restore_dpi(self) -> None:
        if self._previous_dpi:
            self._win.user.SetThreadDpiAwarenessContext(self._previous_dpi)
