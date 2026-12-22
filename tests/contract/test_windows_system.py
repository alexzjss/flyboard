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
