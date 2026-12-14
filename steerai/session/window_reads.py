"""The answer bracket's live window reads ([V2.193], [V2.194], 4c.5d D1): the real `WindowReads`
over user32, for the in-process monitor, the helper's monitor (the target at the open) and the
helper process's hook callbacks. Reads only: nothing here sends input, so the helper may load it
(S6), and v1 never does.

Microsoft Learn (read 2026-12-14; quotes in the D1 evidence file):
- `GetForegroundWindow`: "The foreground window can be NULL in certain circumstances".
- `WindowFromPoint`: NULL when no window exists at the point; the page says it never returns a
  hidden or disabled window. NOT RELIED ON: on Windows 10 19045, with injected input, it RETURNED a
  disabled top-level window (the disabled target owner 3 of 3, a disabled cover 3 of 3; [V2.230],
  PR #608). The owner session repeats that with the real mouse; until then the product relies on
  the documented behaviour through the second read below, and on neither behaviour alone.
- `ChildWindowFromPointEx` (read 2026-12-14), the second read of a click or a wheel ([V2.227],
  [V2.230], [V2.240] (4)): the
  point is in CLIENT coordinates of the parent (`hwndParent`), so the hook's screen point is first
  converted to the desktop window's client coordinates (`ScreenToClient`: nonzero on success, zero
  on failure; "All coordinates are in device units"); only immediate children are searched (over
  the desktop window: the top-level windows); with several containing the point it returns "the
  first window in the list" (the list's order "depends on the Z order"; measured topmost 12 of 12,
  [V2.230]); the parent itself when the point is in no child that meets the flags; NULL when the
  point lies outside the parent or on failure. Flags `CWP_SKIPINVISIBLE | CWP_SKIPTRANSPARENT`,
  never `CWP_SKIPDISABLED`. A NULL, a failed conversion and the desktop window itself are unread,
  hence a takeover. A point on a monitor other than the primary one, and the read's cost with a
  hung window under a real mouse, are measured in the owner session ([V2.230]); the cost measured
  here was p99 0.048 ms, max 3.2 ms over 505 samples, against the hook's 50 ms budget.
- `GetAncestor(GA_ROOTOWNER)`: "the owned root window by walking the chain of parent and owner
  windows"; NULL on failure and for the desktop window.
- `GetWindowThreadProcessId`: returns the id of the thread that CREATED the window, zero for an
  invalid handle, and "If the function fails, the value of the variable is unchanged": so the
  process-id output is zeroed before the call and a thread id of 0 is unread, whatever the
  variable holds.
- `MSLLHOOKSTRUCT.pt` is in per-monitor-aware screen coordinates, so the process that reads the
  window under that point must be Per-Monitor-V2 DPI aware (`per_monitor_v2`), set before any
  window or hook ([V2.193] AB-14; `SetProcessDpiAwarenessContext`: "You must call this API before
  you call any APIs that depend on the DPI awareness", ERROR_ACCESS_DENIED once already set).

Measured (windows-marked tests, `test_window_reads_windows.py`): the root owner of a top-level
unowned window is the window itself, and its `GA_PARENT` is the desktop window; a message-only
window is its own root owner and its `GA_PARENT` is the message-only root, not the desktop. So a
root owner whose parent is not the desktop window is refused (unread): a message-only target can
never bind a bracket (principal's note on #573).

Accepted, unmeasured race: a window handle read by one call can be destroyed and its value reused
by another window before the next call (the window, then its root owner, then its process). The
docs give no bound; a reuse names another process, which [V2.194] records as a false takeover at
worst for the event reads, and the bracket's target is read once, at the open."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from typing import Any, Final

GA_PARENT: Final = 1
GA_ROOTOWNER: Final = 3
DPI_PER_MONITOR_V2: Final = -4
"""`DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2` (windef.h)."""
ERROR_ACCESS_DENIED: Final = 5
CWP_SKIPINVISIBLE: Final = 0x0001
CWP_SKIPTRANSPARENT: Final = 0x0004
"""winuser.h (Microsoft Learn, ChildWindowFromPointEx); `CWP_SKIPDISABLED` (0x0002) is never
used: the second read exists to see disabled windows ([V2.227])."""


class Win32WindowReads:
    """`hook_classifier.WindowReads` over a user32 whose signatures are declared (`load_user32`);
    a fake with the same calls stands in for it in the unit tests. Every failure is None."""

    def __init__(self, user32: Any) -> None:  # Any: a ctypes DLL (or its test stand-in)
        self._u32 = user32

    def foreground(self) -> int | None:
        return int(self._u32.GetForegroundWindow() or 0) or None

    def window_at(self, x: int, y: int) -> int | None:
        return int(self._u32.WindowFromPoint(wintypes.POINT(x, y)) or 0) or None

    def top_window_at(self, x: int, y: int) -> int | None:
        """[V2.227], [V2.230]: the first top-level window at screen point (x, y), disabled
        windows included: the desktop window's child at the point converted to the desktop's
        client coordinates. None when the desktop or the conversion cannot be read, on NULL, and
        when the desktop itself comes back (no application window at the point)."""
        desktop = int(self._u32.GetDesktopWindow() or 0)
        if not desktop:
            return None
        point = wintypes.POINT(x, y)
        if not self._u32.ScreenToClient(desktop, ctypes.byref(point)):
            return None
        found = int(
            self._u32.ChildWindowFromPointEx(
                desktop, point, CWP_SKIPINVISIBLE | CWP_SKIPTRANSPARENT
            )
            or 0
        )
        return found if found and found != desktop else None

    def root_owner(self, window: int) -> int | None:
        """The root owner, refused (None) when it is not a child of the desktop window: a
        message-only window, or a read that failed (measured, see the module doc)."""
        root = int(self._u32.GetAncestor(window, GA_ROOTOWNER) or 0)
        if not root:
            return None
        parent = int(self._u32.GetAncestor(root, GA_PARENT) or 0)
        desktop = int(self._u32.GetDesktopWindow() or 0)
        return root if desktop and parent == desktop else None

    def process_of(self, window: int) -> int | None:
        """The creating process; the output zeroed first and a thread id of 0 unread."""
        pid = wintypes.DWORD(0)
        thread = int(self._u32.GetWindowThreadProcessId(window, ctypes.byref(pid)))
        if not thread:
            return None
        return int(pid.value) or None


def load_user32() -> Any:  # pragma: no cover - Windows only; Any: the ctypes DLL
    """user32 with every call these reads make declared (handles are pointer-width)."""
    u: Any = ctypes.WinDLL("user32", use_last_error=True)  # Any: a ctypes DLL
    u.GetForegroundWindow.argtypes = ()
    u.GetForegroundWindow.restype = ctypes.c_void_p
    u.WindowFromPoint.argtypes = (wintypes.POINT,)
    u.WindowFromPoint.restype = ctypes.c_void_p
    u.GetAncestor.argtypes = (ctypes.c_void_p, wintypes.UINT)
    u.GetAncestor.restype = ctypes.c_void_p
    u.GetDesktopWindow.argtypes = ()
    u.GetDesktopWindow.restype = ctypes.c_void_p
    u.ScreenToClient.argtypes = (ctypes.c_void_p, ctypes.POINTER(wintypes.POINT))
    u.ScreenToClient.restype = wintypes.BOOL
    u.ChildWindowFromPointEx.argtypes = (ctypes.c_void_p, wintypes.POINT, wintypes.UINT)
    u.ChildWindowFromPointEx.restype = ctypes.c_void_p
    u.GetWindowThreadProcessId.argtypes = (ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD))
    u.GetWindowThreadProcessId.restype = wintypes.DWORD
    u.SetProcessDpiAwarenessContext.argtypes = (ctypes.c_void_p,)
    u.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
    u.GetThreadDpiAwarenessContext.argtypes = ()
    u.GetThreadDpiAwarenessContext.restype = ctypes.c_void_p
    u.AreDpiAwarenessContextsEqual.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
    u.AreDpiAwarenessContextsEqual.restype = wintypes.BOOL
    return u


def per_monitor_v2(user32: Any) -> bool:  # Any: a ctypes DLL (or its test stand-in)
    """Make this process Per-Monitor-V2 DPI aware; True when it is (now). A refused set (the
    context was already chosen) is True only if the context in force is Per-Monitor-V2."""
    wanted = ctypes.c_void_p(DPI_PER_MONITOR_V2)
    if user32.SetProcessDpiAwarenessContext(wanted):
        return True
    current = user32.GetThreadDpiAwarenessContext()
    return bool(user32.AreDpiAwarenessContextsEqual(ctypes.c_void_p(current), wanted))
