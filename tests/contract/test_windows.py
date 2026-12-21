import statistics
import sys
import time

import pytest

from flyboard.core.graph import ROLES
from flyboard.core.safety import CancelToken
from flyboard.platform.windows import ROLE_MAP, UIAPlatform, _role, _unicode_inputs


@pytest.mark.parametrize(("control_type", "role"), [
    (50000, "button"), (50004, "textbox"), (50002, "checkbox"), (50030, "textbox"),
    (50005, "link"), (50019, "tab"), (50029, "row"), (50032, "window"), (50100, "group"),
])
def test_role_map(control_type, role):
    assert set(ROLE_MAP.values()) <= ROLES
    assert _role(control_type) == role


def test_unicode_batch_uses_utf16_units_without_return_key():
    batch = _unicode_inputs("é😀\r\n")
    assert [(event.data.keyboard.vk, event.data.keyboard.scan, event.data.keyboard.flags) for event in batch] == [
        (0, 0xE9, 4), (0, 0xE9, 6),
        (0, 0xD83D, 4), (0, 0xD83D, 6), (0, 0xDE00, 4), (0, 0xDE00, 6),
        (0, 0x0A, 4), (0, 0x0A, 6),
    ]


def test_incremental_snapshot_latency(benchmark_window):
    desktop = benchmark_window
    graph = desktop.snapshot()
    assert 250 <= len(graph) <= 350
    field = next(node for node in graph if node.name == "Nome" and node.role == "textbox")
    untouched = next(node for node in graph if node.name == "Benchmark 0")
    elapsed = []
    for i in range(55):
        value = f"Ana {i}"
        desktop.set_value(field, value)
        began = time.perf_counter()
        after = desktop.snapshot()
        duration = (time.perf_counter() - began) * 1000
        assert after.get(field.id).value == value
        assert after.get(untouched.id) is untouched  # no full rebuild
        if i >= 5:
            elapsed.append(duration)
    median = statistics.median(elapsed)
    print(f"Edge UIA incremental snapshot: nodes={len(graph)} samples={len(elapsed)} p50_ms={median:.3f}")
    assert median <= 10


@pytest.mark.windows_desktop
@pytest.mark.skipif(sys.platform != "win32", reason="physical input hooks require Windows")
def test_physical_kill_switch(capsys):
    token = CancelToken()
    desktop = UIAPlatform(cancel=token)
    try:
        desktop.snapshot()
        desktop.press("f12")
        assert not token._event.wait(0.1), "injected input must not cancel"
        for source, instruction in (("keyboard", "press F12 without moving the mouse"),
                                    ("mouse", "move the physical mouse")):
            desktop._hooks.last_cancel = None
            token.reset()
            with capsys.disabled():
                print(f"Now {instruction} (you have 20 seconds).", flush=True)
                assert token._event.wait(20)
            notified = desktop._hooks.last_cancel
            deadline = time.perf_counter() + 0.15
            while notified is None and time.perf_counter() < deadline:
                time.sleep(0.001)
                notified = desktop._hooks.last_cancel
            assert notified is not None
            observed, latency = notified
            with capsys.disabled():
                print(f"Windows physical hook: source={observed} event_to_cancel_ms={latency}")
            assert observed == source
            assert latency <= 50
    finally:
        desktop.close()
