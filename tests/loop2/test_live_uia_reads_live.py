"""D2, measured: the live pattern and raw value reads on a real Chrome page that this test
serves itself (its own profile and window, brought in front as every Chrome test does, at most
with `acquire_foreground`'s tagged zero-distance move; no other window is read or touched).

The measurement behind `UiaElements.pattern_facts` (Microsoft Learn is silent on it): for every
pattern an element lacks, Chrome does not supply the availability property, so
`GetCachedPropertyValueEx(prop, TRUE)` gives the reserved not-supported value and
`GetCachedPropertyValue` gives the documented default FALSE; a supported pattern reads TRUE
both ways. So an absent pattern reads False, never None, and None is left for a failed read.
"""

from __future__ import annotations

import tempfile
import time
from pathlib import Path
from typing import Any

import pytest

from steerai.action.execution import UiaBindings
from steerai.loop2.live_world import AVAILABILITY_IDS, UiaElements
from steerai.loop2.world_ports import WorldPorts, WorldTimes
from steerai.probes.chrome_a11y import CHROME_DEFAULT, launch_chrome, stop_chrome
from steerai.probes.uia_snapshot import UiaClient
from steerai.probes.win_input import acquire_foreground
from steerai.probes.windows import wait_window_for_pid
from steerai.world.effects import poll_tier, value_fact
from steerai.world.elements import Element
from steerai.world.model import Snapshot, WorldModel
from steerai.world.observe2 import FirstTouches

pytestmark = pytest.mark.windows
PAGE = """<!doctype html><title>Reads page</title>
<p>plain paragraph text</p>
<button>Press me</button>
<label><input type="checkbox"> Box</label>
<input type="text" aria-label="Field" value="abc">
<input type="text" aria-label="Empty field" value="">
<input type="password" aria-label="Secret" value="hunter2">
<select aria-label="Pick"><option>a</option><option>b</option></select>
"""
KEY = bytes(range(32))
WANTED = {"plain paragraph text", "Press me", "Box", "Field", "Empty field", "Secret", "Pick"}


def _ready(model: WorldModel, hwnd: int) -> Snapshot:
    deadline = time.monotonic() + 25.0
    while True:
        snapshot = model.observe(hwnd, cap_s=5.0)
        if {e.name for e in snapshot.elements} >= WANTED:
            return snapshot
        if time.monotonic() >= deadline:
            raise AssertionError(f"page never exposed; {snapshot.node_count} nodes")
        time.sleep(0.5)


def _named(snapshot: Snapshot, name: str) -> Element:
    (found,) = [e for e in snapshot.elements if e.name == name]
    return found


def _ports(client: UiaClient, snapshot: Snapshot) -> WorldPorts:
    def never() -> Any:  # Any: no hold runs here
        raise AssertionError("no hold")

    ports = WorldPorts(
        poll_read=never,
        full_from=lambda _seen: never(),
        interrupted=lambda: None,
        clock=time.monotonic,
        touches=FirstTouches(),
        times=WorldTimes(),
        live=UiaElements(client, UiaBindings.load()),
        key=KEY,
        trace=lambda _token: None,
    )
    ports.last = poll_tier(snapshot)
    return ports


@pytest.mark.skipif(not CHROME_DEFAULT.is_file(), reason="Chrome is not installed")
@pytest.mark.usefixtures("warm_chrome")
def test_live_pattern_and_raw_value_reads_on_a_real_page(tmp_path: Path) -> None:
    page = tmp_path / "reads.html"
    page.write_text(PAGE, encoding="utf-8")
    profile = Path(tempfile.mkdtemp(prefix="steer-d2-reads-"))
    proc = launch_chrome(CHROME_DEFAULT, profile, 9362, page.as_uri(), window_size=(900, 640))
    try:
        window = wait_window_for_pid(
            proc.pid, title_contains="Google Chrome", image="chrome.exe", process=proc
        )
        acquire_foreground(window.hwnd)  # this test's own window, as every Chrome test does
        client = UiaClient()
        snapshot = _ready(WorldModel(client), window.hwnd)
        ports = _ports(client, snapshot)
        flags = {
            name: ports.read_pattern_facts(_named(snapshot, name))
            for name in ("plain paragraph text", "Press me", "Box", "Field", "Pick")
        }
        shape = {
            name: None if read is None else (read.invoke, read.toggle, read.selection,
                                             read.expand, read.value)
            for name, read in flags.items()
        }  # fmt: skip
        assert shape == {
            "plain paragraph text": (False, False, False, False, False),
            "Press me": (True, False, False, False, False),
            "Box": (False, True, False, False, True),
            "Field": (False, False, False, False, True),
            "Pick": (False, False, False, True, True),
        }
        for name, read in flags.items():  # the identity is the listed one, the name exactly
            listed = _named(snapshot, name)
            assert read is not None
            assert (read.role, read.name, read.runtime_id) == (
                listed.role,
                listed.name,
                listed.runtime_id,
            )
        field = ports.read_raw_value(_named(snapshot, "Field"))
        assert (field.raw_empty, field.fact) == (False, value_fact("abc", key=KEY))
        assert field.runtime_id == _named(snapshot, "Field").runtime_id
        empty = ports.read_raw_value(_named(snapshot, "Empty field"))
        assert empty.raw_empty is True
        secret = _named(snapshot, "Secret")
        assert secret.secure is True
        assert ports.read_raw_value(secret).fact is None  # listed secure: no call at all
        # the measurement itself: absent is the provider not supplying the property
        text = snapshot.handles[snapshot.elements.index(_named(snapshot, "plain paragraph text"))]
        cached = client.cached_properties(text, AVAILABILITY_IDS)
        reserved = client._uia.ReservedNotSupportedValue
        for prop in AVAILABILITY_IDS:
            assert cached.GetCachedPropertyValue(prop) is False
            unsupported = cached.GetCachedPropertyValueEx(prop, True)
            assert not isinstance(unsupported, bool)
            assert unsupported == reserved
    finally:
        stop_chrome(proc, profile)
