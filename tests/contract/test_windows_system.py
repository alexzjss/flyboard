import sys

import pytest

from flyboard.core.system import SystemAction, SystemResult
from flyboard.platform import create, windows_system

pytestmark = [
    pytest.mark.windows_desktop,
    pytest.mark.skipif(sys.platform != "win32", reason="Windows native system actions"),
]


@pytest.fixture
def system_desktop():
    platform = create("windows")
    try:
        yield platform
    finally:
        platform.close()


def test_native_volume_reads_current_endpoint(system_desktop):
    pytest.importorskip("pycaw")
    try:
        with windows_system._audio_endpoint() as endpoint:
            original = endpoint.GetMasterVolumeLevelScalar()
    except OSError:
        assert system_desktop.system_action(SystemAction.parse("volume", "30")) is SystemResult.UNAVAILABLE
        assert system_desktop.system_action(SystemAction.parse("volume", "mute")) is SystemResult.UNAVAILABLE
        return
    try:
        action = SystemAction.parse("volume", str(round(original * 100)))
        assert system_desktop.system_action(action) is SystemResult.VERIFIED
    finally:
        with windows_system._audio_endpoint() as endpoint:
            endpoint.SetMasterVolumeLevelScalar(original, None)


def test_native_open_explorer_reports_foreground_identity(system_desktop):
    result = system_desktop.system_action(SystemAction.parse("open_app", "explorer"))
    assert result is SystemResult.VERIFIED
    hwnd, _ = system_desktop._win.window()
    assert system_desktop._win.process_name(hwnd) == "explorer.exe"
    assert system_desktop._win.is_app_window(hwnd)


def test_native_switch_named_explorer_window(system_desktop):
    desktop = system_desktop
    assert desktop.system_action(SystemAction.parse("open_app", "explorer")) is SystemResult.VERIFIED
    hwnd, _ = desktop._win.window()
    title = desktop._win.title(hwnd)
    if not title or sum(name == title for _, name in desktop._win.named_windows()) != 1:
        pytest.skip("Requires a uniquely named Explorer window")
    assert desktop.system_action(SystemAction.parse("switch_window", title)) is SystemResult.VERIFIED
    assert desktop._win.window()[0] == hwnd


def test_native_firefox_switch_tab_when_uia_exposes_tab_items(system_desktop):
    desktop = system_desktop
    if not desktop._win.app_windows("firefox.exe"):
        pytest.skip("Requires Firefox with two distinct tabs already open")
    assert desktop.system_action(SystemAction.parse("focus_app", "firefox")) is SystemResult.VERIFIED
    from flyboard.platform.windows_navigation import _tabs

    tabs = _tabs(desktop.snapshot())
    choices = [node for node in tabs if "selected" not in node.states and "invoke" in node.actions
               and sum(other.name == node.name for other in tabs) == 1 and node.name]
    if not choices:
        pytest.skip("Firefox has no other uniquely named selectable UIA tab")
    target = choices[0]
    assert desktop.system_action(SystemAction.parse("switch_tab", target.name)) is SystemResult.VERIFIED
    assert "selected" in desktop.snapshot().get(target.id).states


def test_native_wifi_accepts_current_radio_state_without_changing_it(system_desktop):
    import asyncio

    radios_module = pytest.importorskip("winrt.windows.devices.radios")

    async def current():
        return await radios_module.Radio.get_radios_async()

    radios = [r for r in asyncio.run(current()) if r.kind == radios_module.RadioKind.WI_FI]
    if len(radios) != 1 or radios[0].state not in {radios_module.RadioState.ON, radios_module.RadioState.OFF}:
        pytest.skip("Requires one available Wi-Fi radio")
    expected = "on" if radios[0].state == radios_module.RadioState.ON else "off"
    assert system_desktop.system_action(SystemAction.parse("wifi", expected)) is SystemResult.VERIFIED
