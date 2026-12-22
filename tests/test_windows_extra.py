import re
from pathlib import Path


def test_windows_extra_installs_winrt_projection_dependencies():
    pyproject = (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    windows = re.search(r"(?ms)^windows = \[\n(.*?)^\]", pyproject)[1]
    for projection in ("Devices.Radios", "Media.Control", "Networking.Connectivity"):
        assert f'"winrt-Windows.{projection}[all]>=' in windows
