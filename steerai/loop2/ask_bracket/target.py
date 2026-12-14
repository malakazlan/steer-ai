"""PB's own target application: a child process that owns the windows the ask bracket is bound
to, so the target is another process than the probe and its console ([V2.193]: the target is the
application). Never a window of anything else.

    python -m steerai.loop2.ask_bracket.target

It shows one window titled "Steer probe target" and writes one JSON line `{"main": <handle>,
"pid": <id>}`. Then it reads one command per line on stdin and answers each with one JSON line:

- `modal`: opens a small dialog owned by the target and disables the target behind it
  (`{"modal": <handle>}`), as a modal dialog does.
- `unmodal`: closes that dialog and enables the target again.
- `child`: puts a disabled child control inside the target window (`{"child": <handle>}`,
  [V2.230] (4)); `unchild` removes it.
- `msglog`: the counts of the messages every window of the target was sent since the last
  `msglog` (`MESSAGE_COUNTS`, [V2.227] (1), [V2.230] (3)), then zeroed.
- `hang <seconds>`: answers first, then stops pumping its window thread for that many seconds
  (at most `HANG_MAX_S`), so the window turns hung.
- `quit`, or the end of stdin: closes and exits.

`WindowThread` (one thread with a message pump that creates the probe's windows) is shared with
the probe's side (`ask_bracket.live`), which makes the windows of another process: the overlay,
the backdrop, the panel and the popup. Windows only; `parse_command` is pure.
"""

from __future__ import annotations

import ctypes
import functools
import json
import os
import queue
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable
from ctypes import wintypes
from typing import Any, Final, TypeVar

T = TypeVar("T")

HANG_MAX_S: Final = 60
WM_APP: Final = 0x8000
WM_APP_CALL: Final = WM_APP + 1
WM_QUIT: Final = 0x0012
WS_OVERLAPPEDWINDOW: Final = 0x00CF_0000
WS_POPUP: Final = 0x8000_0000
WS_CHILD: Final = 0x4000_0000
WS_VISIBLE: Final = 0x1000_0000
WS_CAPTION: Final = 0x00C0_0000
WS_BORDER: Final = 0x0080_0000
WS_EX_LAYERED: Final = 0x0008_0000
WS_EX_TRANSPARENT: Final = 0x0000_0020
WS_EX_TOPMOST: Final = 0x0000_0008
WS_EX_TOOLWINDOW: Final = 0x0000_0080
WS_EX_NOACTIVATE: Final = 0x0800_0000
LWA_ALPHA: Final = 0x0000_0002
SWP_NOACTIVATE: Final = 0x0010
TARGET_TITLE: Final = "Steer probe target"
TARGET_RECT: Final = (40, 40, 480, 320)
"""left, top, width, height of the target (physical pixels, the process is Per-Monitor-V2)."""
_CALL_TIMEOUT_S: Final = 10.0
WM_SETCURSOR: Final = 0x0020
HTERROR: Final = -2
BUTTON_MESSAGES: Final = frozenset({*range(0x0201, 0x020A), *range(0x020B, 0x020E)})
"""WM_LBUTTONDOWN .. WM_MBUTTONDBLCLK and WM_XBUTTONDOWN .. WM_XBUTTONDBLCLK (the wheel 0x020A
is not a button)."""
NC_BUTTON_MESSAGES: Final = frozenset({*range(0x00A1, 0x00AA), *range(0x00AB, 0x00AE)})
"""WM_NCLBUTTONDOWN .. WM_NCMBUTTONDBLCLK and WM_NCXBUTTONDOWN .. WM_NCXBUTTONDBLCLK."""
MOUSE_MESSAGES: Final = frozenset({*range(0x0200, 0x020F), *range(0x00A0, 0x00AE)})
"""Every client mouse message (WM_MOUSEMOVE .. WM_MOUSEHWHEEL) and non-client one
(WM_NCMOUSEMOVE .. WM_NCXBUTTONDBLCLK), buttons included."""
MESSAGE_COUNTS: Final = (
    "setcursor", "setcursor_hterror", "setcursor_hterror_button", "buttons", "mouse",
)  # fmt: skip


def count_message(counts: Counter[str], message: int, lparam: int) -> None:
    """[V2.227] (1), [V2.230] (3): one message a window of the target was sent, counted: every
    WM_SETCURSOR, those whose hit-test code (the low word of lParam, signed) is HTERROR, those of
    them whose high word is a button message, every client or non-client button message, and
    every mouse message (buttons included). Codes only."""
    if message == WM_SETCURSOR:
        low = lparam & 0xFFFF
        hit = low - 0x1_0000 if low & 0x8000 else low
        counts["setcursor"] += 1
        if hit == HTERROR:
            counts["setcursor_hterror"] += 1
            if (lparam >> 16) & 0xFFFF in BUTTON_MESSAGES:
                counts["setcursor_hterror_button"] += 1
    else:
        if message in BUTTON_MESSAGES or message in NC_BUTTON_MESSAGES:
            counts["buttons"] += 1
        if message in MOUSE_MESSAGES:
            counts["mouse"] += 1


def parse_command(line: str) -> tuple[str, int] | None:
    """One stdin line as (command, seconds); None for anything else (refused, never run)."""
    words = line.split()
    if words in (["modal"], ["unmodal"], ["child"], ["unchild"], ["quit"], ["msglog"]):
        return words[0], 0
    if len(words) == 2 and words[0] == "hang" and words[1].isdigit():
        seconds = int(words[1])
        if 0 < seconds <= HANG_MAX_S:
            return "hang", seconds
    return None


class _Rect(ctypes.Structure):
    _fields_ = (
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    )


def _user32() -> Any:  # pragma: no cover - Windows only; Any: the ctypes DLL
    u: Any = ctypes.WinDLL("user32", use_last_error=True)  # Any: a ctypes DLL
    h, i, b = wintypes.HWND, ctypes.c_int, wintypes.BOOL
    u.CreateWindowExW.argtypes = (
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, i, i, i, i, h,
        wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
    )  # fmt: skip
    u.CreateWindowExW.restype = h
    u.DestroyWindow.argtypes = (h,)
    u.DestroyWindow.restype = b
    u.EnableWindow.argtypes = (h, b)
    u.EnableWindow.restype = b
    u.SetLayeredWindowAttributes.argtypes = (h, wintypes.COLORREF, wintypes.BYTE, wintypes.DWORD)
    u.SetLayeredWindowAttributes.restype = b
    u.GetWindowRect.argtypes = (h, ctypes.POINTER(_Rect))
    u.GetWindowRect.restype = b
    u.SetWindowPos.argtypes = (h, h, i, i, i, i, wintypes.UINT)
    u.SetWindowPos.restype = b
    u.IsHungAppWindow.argtypes = (h,)
    u.IsHungAppWindow.restype = b
    u.RegisterClassExW.restype = wintypes.ATOM
    u.GetMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), h, wintypes.UINT, wintypes.UINT)
    u.GetMessageW.restype = b
    u.PostThreadMessageW.argtypes = (wintypes.DWORD, wintypes.UINT, wintypes.WPARAM,
                                     wintypes.LPARAM)  # fmt: skip
    u.PostThreadMessageW.restype = b
    u.TranslateMessage.argtypes = (ctypes.POINTER(wintypes.MSG),)
    u.DispatchMessageW.argtypes = (ctypes.POINTER(wintypes.MSG),)
    u.DefWindowProcW.argtypes = (h, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    u.DefWindowProcW.restype = ctypes.c_ssize_t
    return u


class _WndClassExW(ctypes.Structure):
    _fields_ = (
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    )


class WindowThread:  # pragma: no cover - Windows only
    """One thread with a message pump; every window it makes lives on it. The window procedure
    is `DefWindowProcW` itself: the probe's windows only need to exist, show a colour, take a
    click and be destroyed; a `logged` window's procedure first counts its messages in
    `messages` (`count_message`), then calls `DefWindowProcW`. `call` runs a function on the
    thread and returns its value."""

    def __init__(self) -> None:
        self._u = _user32()
        self._gdi: Any = ctypes.WinDLL("gdi32", use_last_error=True)  # Any: a ctypes DLL
        self._gdi.CreateSolidBrush.argtypes = (wintypes.COLORREF,)
        self._gdi.CreateSolidBrush.restype = wintypes.HBRUSH
        self._calls: queue.Queue[Callable[[], None]] = queue.Queue()
        self._classes: dict[tuple[int, bool], str] = {}
        self.messages: Counter[str] = Counter()
        """Counted on the window thread; read and zeroed there through `call`."""
        proc_type = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
                                       wintypes.WPARAM, wintypes.LPARAM)  # fmt: skip

        def logged(hwnd: int, message: int, wparam: int, lparam: int) -> int:
            count_message(self.messages, int(message), int(lparam or 0) & 0xFFFF_FFFF)
            return int(self._u.DefWindowProcW(hwnd, message, wparam, lparam))

        self._logged = proc_type(logged)  # kept: the class holds a pointer to it
        self._thread_id = 0
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, name="steer-pb-windows", daemon=True)

    def start(self) -> None:
        self._thread.start()
        if not self._ready.wait(_CALL_TIMEOUT_S):
            raise OSError("the window thread did not start")

    def stop(self) -> None:
        if self._thread_id:
            self._u.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        self._thread.join(_CALL_TIMEOUT_S)

    def post(self, fn: Callable[[], None]) -> None:
        """Run `fn` on the thread without waiting (the hang uses it)."""
        self._calls.put(fn)
        if not self._u.PostThreadMessageW(self._thread_id, WM_APP_CALL, 0, 0):
            raise OSError(ctypes.get_last_error(), "PostThreadMessageW failed")

    def call(self, fn: Callable[[], T]) -> T:
        done = threading.Event()
        box: list[T] = []
        errors: list[BaseException] = []

        def run() -> None:
            try:
                box.append(fn())
            except Exception as exc:  # noqa: BLE001 - handed back to the caller, raised there
                errors.append(exc)
            done.set()

        self.post(run)
        if not done.wait(_CALL_TIMEOUT_S):
            raise OSError("the window thread did not answer")
        if errors:
            raise errors[0]
        return box[0]

    def _run(self) -> None:
        k: Any = ctypes.WinDLL("kernel32", use_last_error=True)  # Any: a ctypes DLL
        k.GetCurrentThreadId.restype = wintypes.DWORD
        self._thread_id = int(k.GetCurrentThreadId())
        msg = wintypes.MSG()
        self._u.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)  # makes this thread's queue
        self._ready.set()
        while self._u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if not msg.hWnd and msg.message == WM_APP_CALL:
                while not self._calls.empty():
                    self._calls.get_nowait()()
                continue
            self._u.TranslateMessage(ctypes.byref(msg))
            self._u.DispatchMessageW(ctypes.byref(msg))

    # ---- what runs on the thread (through `call`) ----------------------------------------------

    def _class(self, color: int, *, logged: bool = False) -> str:
        name = self._classes.get((color, logged))
        if name is not None:
            return name
        name = f"SteerProbe{'Logged' if logged else ''}{color:06x}"
        wc = _WndClassExW()
        wc.cbSize = ctypes.sizeof(_WndClassExW)
        proc = self._logged if logged else self._u.DefWindowProcW
        wc.lpfnWndProc = ctypes.cast(proc, ctypes.c_void_p).value
        wc.hbrBackground = self._gdi.CreateSolidBrush(color)
        wc.lpszClassName = name
        if not self._u.RegisterClassExW(ctypes.byref(wc)):
            raise OSError(ctypes.get_last_error(), "RegisterClassExW failed")
        self._classes[(color, logged)] = name
        return name

    def create(  # noqa: PLR0913 - one window's fields, keyword-only
        self,
        *,
        title: str,
        rect: tuple[int, int, int, int],
        color: int,
        style: int,
        ex_style: int = 0,
        parent: int = 0,
        logged: bool = False,
    ) -> int:
        def make() -> int:
            left, top, width, height = rect
            hwnd = self._u.CreateWindowExW(
                ex_style, self._class(color, logged=logged), title, style, left, top, width, height,
                parent or None, None, None, None,
            )  # fmt: skip
            if not hwnd:
                raise OSError(ctypes.get_last_error(), "CreateWindowExW failed")
            return int(hwnd)

        return self.call(make)

    def destroy(self, hwnd: int) -> None:
        self.call(lambda: self._u.DestroyWindow(hwnd))

    def enable(self, hwnd: int, *, on: bool) -> None:
        self.call(lambda: self._u.EnableWindow(hwnd, on))

    def alpha(self, hwnd: int, value: int) -> None:
        self.call(lambda: self._u.SetLayeredWindowAttributes(hwnd, 0, value, LWA_ALPHA))

    def topmost(self, hwnd: int) -> None:
        """Put `hwnd` on top of the topmost band (HWND_TOPMOST; no move, no size, no activate)."""
        flags = SWP_NOACTIVATE | 0x0001 | 0x0002  # SWP_NOSIZE | SWP_NOMOVE
        self.call(lambda: self._u.SetWindowPos(hwnd, wintypes.HWND(-1), 0, 0, 0, 0, flags))

    def take_messages(self) -> dict[str, int]:
        """The counts since the last take, zeroed (on the window thread)."""

        def take() -> dict[str, int]:
            counts = {name: self.messages[name] for name in MESSAGE_COUNTS}
            self.messages.clear()
            return counts

        return self.call(take)

    def below(self, hwnd: int, above: int) -> None:
        """Put `hwnd` directly under `above` in the z-order (no move, no size)."""
        flags = SWP_NOACTIVATE | 0x0001 | 0x0002  # SWP_NOSIZE | SWP_NOMOVE
        self.call(lambda: self._u.SetWindowPos(hwnd, above, 0, 0, 0, 0, flags))


def window_rect(hwnd: int) -> tuple[int, int, int, int]:  # pragma: no cover - Windows only
    """left, top, width, height of a window this probe made."""
    rect = _Rect()
    if not _user32().GetWindowRect(hwnd, ctypes.byref(rect)):
        raise OSError(ctypes.get_last_error(), "GetWindowRect failed")
    return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top


def is_hung(hwnd: int) -> bool:  # pragma: no cover - Windows only
    return bool(_user32().IsHungAppWindow(hwnd))


def _say(reply: dict[str, int]) -> None:  # pragma: no cover - the child's stdout
    sys.stdout.write(json.dumps(reply) + "\n")
    sys.stdout.flush()


def main() -> int:  # pragma: no cover - Windows only, the probe's child process
    from steerai.session.window_reads import load_user32, per_monitor_v2  # noqa: PLC0415

    per_monitor_v2(load_user32())
    ui = WindowThread()
    ui.start()
    main_hwnd = ui.create(title=TARGET_TITLE, rect=TARGET_RECT, color=0x00C8E6F0,
                          style=WS_OVERLAPPEDWINDOW | WS_VISIBLE, logged=True)  # fmt: skip
    _say({"main": main_hwnd, "pid": os.getpid()})
    dialog = child = 0
    for line in sys.stdin:
        command = parse_command(line)
        if command is None:
            _say({"refused": 1})
            continue
        name, seconds = command
        if name == "quit":
            break
        if name == "modal" and not dialog:
            left, top, _w, _h = window_rect(main_hwnd)
            dialog = ui.create(title="Steer probe dialog", rect=(left + 90, top + 80, 300, 160),
                               color=0x00F0F0F0, style=WS_POPUP | WS_CAPTION | WS_VISIBLE,
                               parent=main_hwnd, logged=True)  # fmt: skip
            ui.enable(main_hwnd, on=False)
            _say({"modal": dialog})
        elif name == "unmodal" and dialog:
            ui.enable(main_hwnd, on=True)
            ui.destroy(dialog)
            dialog = 0
            _say({"ok": 1})
        elif name == "child" and not child:
            child = ui.create(title="", rect=(60, 60, 200, 80), color=0x00909090,
                              style=WS_CHILD | WS_VISIBLE, parent=main_hwnd,
                              logged=True)  # fmt: skip
            ui.enable(child, on=False)
            _say({"child": child})
        elif name == "unchild" and child:
            ui.destroy(child)
            child = 0
            _say({"ok": 1})
        elif name == "msglog":
            _say(ui.take_messages())
        elif name == "hang":
            _say({"ok": 1})
            ui.post(functools.partial(time.sleep, seconds))
        else:
            _say({"refused": 1})
    ui.call(lambda: ui._u.DestroyWindow(main_hwnd))
    ui.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
