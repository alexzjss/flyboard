from flyboard.platform.base import ActionUnavailable, Platform


def create(name: str = "auto", **options) -> Platform:
    """`browser` (Playwright, any OS), `windows` (UI Automation) or `auto`."""
    import sys
    if name == "auto":
        name = "windows" if sys.platform == "win32" else "browser"
    if name == "browser":
        from flyboard.platform.browser import BrowserPlatform
        return BrowserPlatform.launch(**options)
    if name == "windows":
        from flyboard.platform.windows import UIAPlatform
        return UIAPlatform(**options)
    raise ValueError(f"unknown platform {name!r}")


__all__ = ["ActionUnavailable", "Platform", "create"]
