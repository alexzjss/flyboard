"""Windows system actions. Native clients are loaded only when used."""
from __future__ import annotations

from contextlib import contextmanager

from flyboard.core.system import SystemResult


@contextmanager
def _audio_endpoint():
    import comtypes
    from pycaw.pycaw import AudioUtilities

    comtypes.CoInitialize()
    try:
        yield AudioUtilities.GetSpeakers().EndpointVolume
    finally:
        comtypes.CoUninitialize()


def volume(value: int | str) -> SystemResult:
    dispatched = False
    try:
        with _audio_endpoint() as endpoint:
            if isinstance(value, int):
                scalar = value / 100
                endpoint.SetMasterVolumeLevelScalar(scalar, None)
                dispatched = True
                verified = abs(endpoint.GetMasterVolumeLevelScalar() - scalar) <= 0.005
            else:
                muted = value == "mute"
                endpoint.SetMute(muted, None)
                dispatched = True
                verified = bool(endpoint.GetMute()) == muted
    except (ImportError, AttributeError, OSError):
        return SystemResult.UNVERIFIED if dispatched else SystemResult.UNAVAILABLE
    return SystemResult.VERIFIED if verified else SystemResult.UNVERIFIED
