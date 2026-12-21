from flyboard.core.safety import CancelToken
from flyboard.platform.base import ActionUnavailable, KillSwitch, Platform


def create(name: str = "auto", *, cancel: CancelToken | None = None, **options) -> Platform:
    """`browser` (Playwright, any OS), `windows` (UI Automation) or `auto`.

    `cancel` is the caller's kill-switch token; backends with physical-input hooks cancel that one.
    """
    import sys
    if name == "auto":
        name = "windows" if sys.platform == "win32" else "browser"
    if name == "browser":
        from flyboard.platform.browser import BrowserPlatform
        return BrowserPlatform.launch(**options)
    if name == "windows":
        from flyboard.platform.windows import UIAPlatform
        return UIAPlatform(cancel=cancel, **options)
    raise ValueError(f"unknown platform {name!r}")


__all__ = ["ActionUnavailable", "KillSwitch", "Platform", "create"]
