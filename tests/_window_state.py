"""What a live test prints when a look at its own Chrome window fails (#602): how long the look
took and whether the window's thread answers a message now. A UIA_E_TIMEOUT (0x80131505) with a
window that answers points at UI Automation; one that does not answer points at the app's
own thread (a suspended Chrome reproduces the CI failure: 30.7 s, then the window answers).
A page tree never exposed with only Chrome's frame read (37 nodes) is what a covered window
shows (another window in front: 4 of 5 never exposed in 20 s, local probe), so that failure
names the window in front by its process image (never its title)."""

from __future__ import annotations

import ctypes
import time
from ctypes import wintypes

from steerai.probes.win_input import foreground_hwnd
from steerai.probes.windows import is_window, process_name, window_pid

WM_NULL = 0x0000
SMTO_ABORTIFHUNG = 0x0002
ANSWER_MS = 1000
"""How long the window gets to answer WM_NULL: well under a test's 60 s, long enough that a
thread pumping messages answers (unmeasured beyond the probe: a running Chrome answers at once)."""


def window_answers(hwnd: int, timeout_ms: int = ANSWER_MS) -> bool:
    """`SendMessageTimeoutW(WM_NULL, SMTO_ABORTIFHUNG)`: whether the window's thread processed
    a message within `timeout_ms` (learn.microsoft.com, SendMessageTimeoutW)."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.SendMessageTimeoutW.argtypes = (
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
        wintypes.UINT,
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_size_t),
    )
    user32.SendMessageTimeoutW.restype = ctypes.c_ssize_t
    result = ctypes.c_size_t(0)
    sent = user32.SendMessageTimeoutW(
        hwnd, WM_NULL, 0, 0, SMTO_ABORTIFHUNG, timeout_ms, ctypes.byref(result)
    )
    return bool(sent)


def note_failed_look(exc: BaseException, hwnd: int, started: float) -> None:
    """Add the window's state to `exc`, so the next failure decides the cause (#602)."""
    exc.add_note(
        f"#602 look failed after {time.monotonic() - started:.1f} s; window {hwnd:#x} "
        f"exists {is_window(hwnd)}, answers WM_NULL within {ANSWER_MS} ms {window_answers(hwnd)}"
    )


def front_state(hwnd: int) -> str:
    """Whether `hwnd` is the foreground window, and the image of the one that is (#602)."""
    front = foreground_hwnd()
    pid = window_pid(front) if front else 0
    image = process_name(pid) if pid else ""
    return f"our window in front {front == hwnd}, front window's image {image!r}"
