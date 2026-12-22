"""Windows system actions. Native clients are loaded only when used."""
from __future__ import annotations

import asyncio
import os
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import unquote_plus, urlsplit

from flyboard.core.graph import norm
from flyboard.core.system import APP_ALIASES, APPS, SETTINGS_PAGES, SystemAmbiguous, SystemResult
from flyboard.platform.base import ActionUnavailable

_APP_PATHS = {
    "edge": ("Microsoft/Edge/Application/msedge.exe",),
    "chrome": ("Google/Chrome/Application/chrome.exe",),
    "firefox": ("Mozilla Firefox/firefox.exe",),
    "brave": ("BraveSoftware/Brave-Browser/Application/brave.exe",),
    "zen": ("Zen Browser/zen.exe", "Zen Browser/Application/zen.exe"),
    "vscode": ("Microsoft VS Code/Code.exe", "Programs/Microsoft VS Code/Code.exe"),
    "claude": ("Programs/Claude/Claude.exe",),
}
_RENDERER_ACCESS = {"edge", "chrome", "brave", "spotify", "claude", "discord", "vscode"}
_RENDERER_FLAG = "--force-renderer-accessibility"
_SPOTIFY_PACKAGE = r"shell:AppsFolder\SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify"
_SEARCH_PROCESSES = {"searchhost.exe", "searchapp.exe", "searchui.exe"}
BROWSER_PROCESSES = {"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "zen.exe"}


def _launch_target(app: str) -> str | None:
    import winreg

    exe = APPS[app]
    if app in {"explorer", "notepad"}:
        return str(Path(os.environ["SystemRoot"]) / exe)
    key = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (0, winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
            try:
                with winreg.OpenKey(hive, key, 0, winreg.KEY_READ | view) as handle:
                    path = Path(os.path.expandvars(winreg.QueryValue(handle, None).strip('"')))
                if path.is_absolute() and path.name.lower() == exe and path.is_file():
                    return str(path)
            except OSError:
                pass
    for root in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        if root in os.environ:
            for relative in _APP_PATHS.get(app, ()):
                path = Path(os.environ[root]) / relative
                if path.is_file():
                    return str(path)
    if app == "spotify":
        if root := os.environ.get("APPDATA"):
            path = Path(root) / "Spotify" / "Spotify.exe"
            if path.is_file():
                return str(path)
        return _SPOTIFY_PACKAGE
    if app in {"claude", "discord"} and (root := os.environ.get("LOCALAPPDATA")):
        paths = [path for path in (Path(root) / app).glob(f"app-*/{exe}") if path.is_file()]
        if paths:
            return str(max(paths, key=lambda path: path.stat().st_mtime))
    return None


def _until(cancel, predicate, seconds: float = 3):
    deadline = time.monotonic() + seconds
    while True:
        cancel.check()
        if found := predicate():
            return found
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.05)


def app_action(platform, app: str, launch: bool) -> SystemResult:
    win = platform._win
    exe = APPS[app]

    def active():
        hwnd, _ = win.window()
        if win.is_app_window(hwnd, exe):
            return hwnd
        return None

    def activate(hwnd):
        foreground, _ = win.window()
        if win.process_name(foreground) in _SEARCH_PROCESSES:
            try:
                platform.press("esc")
            except ActionUnavailable:
                return
            _until(platform.cancel, lambda: win.window()[0] != foreground, seconds=0.5)
        platform.cancel.check()
        win.activate(hwnd)

    platform.cancel.check()
    if hwnd := active():
        _warn_renderer(platform, app, hwnd)
        return SystemResult.VERIFIED
    candidates = win.app_windows(exe)
    if candidates:
        _warn_renderer(platform, app, candidates[0])
        activate(candidates[0])
    elif launch and (target := _launch_target(app)):
        try:
            if app in _RENDERER_ACCESS and not target.startswith("shell:"):
                os.startfile(target, arguments=_RENDERER_FLAG)
            else:
                os.startfile(target)
        except OSError:
            return SystemResult.UNAVAILABLE
        attempted = False

        def launched():
            nonlocal attempted
            if hwnd := active():
                return hwnd
            if not attempted and (windows := win.app_windows(exe)):
                attempted = True
                activate(windows[0])
            return None

        hwnd = _until(platform.cancel, launched)
        if not hwnd:
            return SystemResult.UNVERIFIED
        if app in _RENDERER_ACCESS:
            if target.startswith("shell:"):
                notify = getattr(platform, "app_notice", None)
                if notify:
                    notify("A versão empacotada abriu sem a opção de acessibilidade do conteúdo.")
            else:
                platform._accessible_launches = getattr(platform, "_accessible_launches", set()) | {hwnd}
        return SystemResult.VERIFIED
    else:
        return SystemResult.UNAVAILABLE
    return SystemResult.VERIFIED if _until(platform.cancel, active) else SystemResult.UNVERIFIED


def _warn_renderer(platform, app: str, hwnd: int) -> None:
    notify = getattr(platform, "app_notice", None)
    if notify and app in _RENDERER_ACCESS and hwnd not in getattr(platform, "_accessible_launches", ()):
        notify("O aplicativo já está aberto; não posso confirmar que a acessibilidade do conteúdo está ativada.")


def search(platform, query: str) -> SystemResult:
    def searchbox():
        hwnd, _ = platform._win.window()
        if platform._win.process_name(hwnd) not in _SEARCH_PROCESSES:
            return None
        box = platform.snapshot().focused
        if box and box.role == "textbox" and "editable" in box.states and "password" not in box.states \
                and platform._win.window()[0] == hwnd:
            return box
        return None

    platform.press("win+s")
    if not _until(platform.cancel, searchbox):
        return SystemResult.UNVERIFIED
    try:
        platform.press("ctrl+a")
        if not searchbox():
            return SystemResult.UNVERIFIED
        platform.insert_text(query)
    except ActionUnavailable:
        return SystemResult.UNVERIFIED
    return (SystemResult.VERIFIED if _until(platform.cancel, lambda: (
        (box := searchbox()) is not None and box.value == query
    )) else SystemResult.UNVERIFIED)


def search_browser(platform, query: str, *, site: bool = False) -> SystemResult:
    win = platform._win
    hwnd = win.window()[0]
    process = win.process_name(hwnd)
    if process not in BROWSER_PROCESSES:
        return SystemResult.UNAVAILABLE
    gecko = process in {"firefox.exe", "zen.exe"}

    def is_address(node):
        automation_id = node.automation_id.casefold()
        if gecko and automation_id == "urlbar-input":
            return node.role in {"combobox", "textbox"}
        return node.role == "textbox" and "editable" in node.states and (
            automation_id in {"urlbar", "urlbar-input", "addresseditbox"}
            or norm(node.name) in {"address and search bar", "search or enter address", "address bar",
                                   "barra de endereço e pesquisa", "pesquisar ou digitar endereço",
                                   "barra de endereços"})

    def observe(focused=False):
        if win.window()[0] != hwnd:
            return None
        graph = platform.snapshot()
        matches = [node for node in graph if not {"password", "disabled", "offscreen"} & node.states
                   and is_address(node)]
        if win.window()[0] == hwnd and len(matches) == 1 and (not focused or graph.focused == matches[0]):
            return matches[0], graph
        return None

    def page_url(state, page_title):
        box, graph = state
        address = box.value or ""
        if gecko:
            if norm(page_title).replace("’", "'").startswith(("problem loading page", "hmm. we're having trouble")):
                return None
            docs = []
            values = (node.value for node in graph if node.role == "textbox" and node.value
                      and not {"offscreen", "editable", "password"} & node.states
                      and any(parent.automation_id == "tabbrowser-tabpanels" for parent in graph.ancestors(node)))
            for index, value in enumerate((address, *values)):
                try:
                    parsed = urlsplit(value)
                    if parsed.scheme == "about" and parsed.path.casefold() in {"neterror", "certerror", "blocked"}:
                        return None
                    if index != 0 and parsed.scheme in {"http", "https"} and parsed.hostname:
                        docs.append(value)
                except ValueError:
                    continue
            if len(docs) == 1:
                return docs[0]
        return address

    before = observe()
    title = win.title(hwnd)
    previous_url = page_url(before, title) if before else ""
    literal = "https://" + query if site else "? " + query
    try:
        platform.press("ctrl+l")
        state = _until(platform.cancel, lambda: observe(True), seconds=.6)
        if not state:
            return SystemResult.UNVERIFIED
        if gecko and site:
            revert = next((node for node in state[1] if node.automation_id == "urlbar-revert-button"
                           and node.role == "button" and "offscreen" not in node.states), None)
            if revert:
                if "invoke" not in revert.actions or win.window()[0] != hwnd:
                    return SystemResult.UNVERIFIED
                platform.invoke(revert)
                if win.window()[0] != hwnd:
                    return SystemResult.UNVERIFIED
                platform.press("ctrl+l")
                if not _until(platform.cancel, lambda: observe(True), seconds=.6):
                    return SystemResult.UNVERIFIED
            elif process == "zen.exe":
                # Clear the selected value, then exit any search mode in the empty floating URL bar.
                platform.press("backspace")
                if not _until(platform.cancel, lambda: (state := observe(True)) and state[0].value == "", seconds=.6):
                    return SystemResult.UNVERIFIED
                platform.press("backspace")
                if not _until(platform.cancel, lambda: observe(True), seconds=.6):
                    return SystemResult.UNVERIFIED
        platform.insert_text(literal)
        if process == "zen.exe" and not site:
            # The floating URL bar can still have a top-site shortcut selected while entering search mode.
            platform.wait_settled(quiet_ms=150, timeout_ms=600)
        # Gecko can consume the search shortcut or autocomplete the root slash.
        typed = {literal}
        if gecko:
            typed.add(literal + "/" if site else query)
        if not _until(platform.cancel, lambda: (state := observe(True)) and state[0].value in typed, seconds=.6):
            return SystemResult.UNVERIFIED
        platform.press("enter")

        def navigated():
            current = observe()
            if not current:
                return False
            current_title = win.title(hwnd)
            url = page_url(current, current_title)
            if url is None:
                return False
            if site:
                parsed = urlsplit(url if "://" in url else "https://" + url)
                return parsed.hostname == query and (
                    bool(current_title and current_title != title)
                    or (url != previous_url and (url not in typed or current[1].focused != current[0])))
            if gecko:
                return ((current_title != title and norm(query) in norm(current_title))
                        or (url not in typed and url != previous_url and norm(query) in norm(unquote_plus(url))))
            return bool((url and url not in typed and url != previous_url)
                        or (current_title and current_title != title))

        return SystemResult.VERIFIED if _until(platform.cancel, navigated) else SystemResult.UNVERIFIED
    except (ActionUnavailable, ValueError):
        return SystemResult.UNVERIFIED


def search_app(platform, query: str) -> SystemResult:
    from flyboard.router.rules import similarity

    choices = [(app, max(similarity(query, name) for name in names)) for app, names in APP_ALIASES.items()]
    installed = [(app, score) for app, score in choices if score >= .68
                 and (_launch_target(app) or platform._win.app_windows(APPS[app]))]
    best = max((score for _, score in installed), default=0)
    matches = [app for app, score in installed if score >= best - .08]
    if len(matches) == 1:
        return app_action(platform, matches[0], True)
    if matches:
        raise SystemAmbiguous(tuple(APP_ALIASES[app][0] for app in matches))
    return search(platform, query)


def search_explorer(platform, query: str) -> SystemResult:
    win = platform._win
    hwnd = win.root_owner(win.window()[0])
    if not win.is_app_window(hwnd, APPS["explorer"]):
        return SystemResult.UNAVAILABLE

    def observe(*, focused=False):
        foreground = win.window()[0]
        if win.root_owner(foreground) != hwnd:
            return None
        graph = platform.snapshot()
        boxes = [node for node in graph if node.automation_id == "SearchEditBox" and node.role == "textbox"
                 and "editable" in node.states and not {"password", "disabled", "offscreen"} & node.states]
        if len(boxes) == 1 and (not focused or graph.focused == boxes[0]) and win.window()[0] == foreground:
            return boxes[0], graph
        return None

    def searchbox(*, focused=False):
        state = observe(focused=focused)
        return state[0] if state else None

    def results(graph):
        panes = [node for node in graph if node.automation_id.casefold() in {"itemsview", "uiitemsview"}
                 and "offscreen" not in node.states]
        if len(panes) != 1:
            return None
        return frozenset((item.id, item.name) for item in graph
                         if item.role in {"listitem", "row"} and panes[0] in graph.ancestors(item))

    try:
        box = _until(platform.cancel, searchbox)
        if not box or "focus" not in box.actions:
            return SystemResult.UNAVAILABLE
        platform.cancel.check()
        platform.focus(box)
        if not _until(platform.cancel, lambda: searchbox(focused=True)):
            return SystemResult.UNVERIFIED
        platform.press("ctrl+a")
        if not searchbox(focused=True):
            return SystemResult.UNVERIFIED
        platform.insert_text(query)
        if not _until(platform.cancel, lambda: (box := searchbox(focused=True)) and box.value == query):
            return SystemResult.UNVERIFIED
        state = observe(focused=True)
        if not state or state[0].value != query:
            return SystemResult.UNVERIFIED
        before_title, before_results = win.title(hwnd), results(state[1])
        platform.press("enter")

        def results_visible():
            if win.root_owner(win.window()[0]) != hwnd:
                return False
            after_title = win.title(hwnd)
            if before_title and after_title and before_title != after_title:
                return True
            state = observe()
            if state and state[0].value == query and before_results is not None:
                after_results = results(state[1])
                return after_results is not None and after_results != before_results
            return False

        return SystemResult.VERIFIED if _until(platform.cancel, results_visible) else SystemResult.UNVERIFIED
    except ActionUnavailable:
        return SystemResult.UNVERIFIED


def _settings_window(platform) -> bool:
    hwnd, _ = platform._win.window()
    return platform._win.hosts_settings(hwnd)


def _open_settings(page: str) -> bool:
    try:
        os.startfile("ms-settings:" + SETTINGS_PAGES[page][0])
    except OSError:
        return False
    return True


def settings(platform, page: str) -> SystemResult:
    def is_header(graph, node):
        if node.role == "heading":
            return True
        if node.role != "text":
            return False
        if "header" in node.automation_id.casefold():
            return True
        ancestors = tuple(graph.ancestors(node))
        return (not node.automation_id and len(ancestors) >= 2 and ancestors[0].role == "group"
                and all(parent.role == "window" for parent in ancestors[1:]))

    def page_visible():
        if not _settings_window(platform):
            return False
        graph = platform.snapshot()
        titles = {norm(name) for name in SETTINGS_PAGES[page][1]}
        return _settings_window(platform) and any(
            norm(node.name) in titles and "offscreen" not in node.states
            and is_header(graph, node)
            for node in graph
        )

    if not _open_settings(page):
        return SystemResult.UNAVAILABLE
    return SystemResult.VERIFIED if _until(platform.cancel, page_visible) else SystemResult.UNVERIFIED


def _radio_api():
    from winrt.windows.devices import radios

    return radios


async def _set_wifi(enabled: bool, cancel) -> SystemResult:
    api = _radio_api()
    dispatched = False
    try:
        radios = [radio for radio in await asyncio.wait_for(api.Radio.get_radios_async(), 3)
                  if radio.kind == api.RadioKind.WI_FI]
        if len(radios) != 1:
            return SystemResult.UNAVAILABLE
        radio = radios[0]
        desired = api.RadioState.ON if enabled else api.RadioState.OFF
        if radio.state == desired:
            return SystemResult.VERIFIED
        if await asyncio.wait_for(api.Radio.request_access_async(), 3) != api.RadioAccessStatus.ALLOWED:
            return SystemResult.UNAVAILABLE
        cancel.check()
        dispatched = True
        if await asyncio.wait_for(radio.set_state_async(desired), 3) != api.RadioAccessStatus.ALLOWED:
            return SystemResult.UNAVAILABLE
        for _ in range(20):
            cancel.check()
            if radio.state == desired:
                return SystemResult.VERIFIED
            await asyncio.sleep(0.05)
    except (OSError, asyncio.TimeoutError):
        return SystemResult.UNVERIFIED if dispatched else SystemResult.UNAVAILABLE
    return SystemResult.UNVERIFIED


def wifi(platform, enabled: bool) -> SystemResult:
    try:
        result = asyncio.run(_set_wifi(enabled, platform.cancel))
    except ImportError:
        result = SystemResult.UNAVAILABLE
    if result is SystemResult.UNAVAILABLE:
        platform.cancel.check()
        if _open_settings("wifi"):
            return SystemResult.UNVERIFIED
    return result


def _active_wifi_profiles() -> set[str]:
    from winrt.windows.networking.connectivity import NetworkConnectivityLevel, NetworkInformation

    return {profile.profile_name for profile in NetworkInformation.get_connection_profiles()
            if profile.is_wlan_connection_profile
            and profile.get_network_connectivity_level() != NetworkConnectivityLevel.NONE}


def wifi_connect(platform, profile: str) -> SystemResult:
    try:
        if profile in _active_wifi_profiles():
            return SystemResult.VERIFIED
    except (ImportError, OSError):
        return SystemResult.UNAVAILABLE
    cmd = str(Path(os.environ["SystemRoot"]) / "System32" / "netsh.exe")
    platform.cancel.check()
    try:
        process = subprocess.run([cmd, "wlan", "connect", f"name={profile}"],
                                 capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW,
                                 timeout=3, check=False)
    except subprocess.TimeoutExpired:
        return SystemResult.UNVERIFIED
    except OSError:
        return SystemResult.UNAVAILABLE
    if process.returncode:
        return SystemResult.UNAVAILABLE
    try:
        matched = _until(platform.cancel, lambda: profile in _active_wifi_profiles(), seconds=5)
    except OSError:
        matched = False
    return SystemResult.VERIFIED if matched else SystemResult.UNVERIFIED


def airplane(platform, enabled: bool) -> SystemResult:
    names = {norm(name) for name in SETTINGS_PAGES["airplane"][1]}

    def switch():
        if not _settings_window(platform):
            return None
        graph = platform.snapshot()
        matches = [node for node in graph if norm(node.name) in names and "toggle" in node.actions
                   and not {"disabled", "offscreen"} & node.states]
        return matches[0] if len(matches) == 1 and _settings_window(platform) else None

    if not _open_settings("airplane"):
        return SystemResult.UNAVAILABLE
    node = _until(platform.cancel, switch)
    if node is None:
        return SystemResult.UNVERIFIED
    try:
        state = platform._call("act", "system_toggle_state", node)
        if state is None:
            return SystemResult.UNVERIFIED
        if state == enabled:
            return SystemResult.VERIFIED
        platform.cancel.check()
        platform._call("act", "system_toggle", node)
        confirmed = _until(platform.cancel, lambda: (target := switch()) is not None
                           and platform._call("act", "system_toggle_state", target) == enabled)
    except ActionUnavailable:
        return SystemResult.UNVERIFIED
    return SystemResult.VERIFIED if confirmed else SystemResult.UNVERIFIED


async def _media_session(track: bool):
    from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager

    manager = await GlobalSystemMediaTransportControlsSessionManager.request_async()
    session = manager.get_current_session()
    if session is None:
        return None
    info = session.get_playback_info()
    status = info.playback_status.name.casefold() if info is not None else ""
    metadata = await session.try_get_media_properties_async() if track else None
    item = (metadata.title, metadata.artist, metadata.track_number) if metadata else None
    return session.source_app_user_model_id, status, item


def media(cancel, action: str, send) -> SystemResult:
    track = action in {"next", "previous"}
    desired = {"play": "playing", "pause": "paused"}.get(action)

    async def perform():
        async def read():
            try:
                return await asyncio.wait_for(_media_session(track), 0.5)
            except (ImportError, OSError, asyncio.TimeoutError):
                return None

        before = await read()
        if desired:
            if not before or before[1] not in {"playing", "paused"}:
                return SystemResult.UNAVAILABLE
            if before[1] == desired:
                return SystemResult.VERIFIED
        cancel.check()
        send()
        if before is not None:
            until = time.monotonic() + 1.5
            while time.monotonic() < until:
                cancel.check()
                after = await read()
                if after is not None and after[0] == before[0]:
                    if track and before[2] and after[2] and before[2] != after[2]:
                        return SystemResult.VERIFIED
                    if not track and after[1] in {"playing", "paused"} and before[1] in {"playing", "paused"}:
                        if after[1] == desired or (desired is None and after[1] != before[1]):
                            return SystemResult.VERIFIED
                await asyncio.sleep(0.05)
        return SystemResult.UNVERIFIED

    return asyncio.run(perform())


@contextmanager
def _audio_endpoint():
    import comtypes
    from pycaw.pycaw import AudioUtilities

    comtypes.CoInitialize()
    try:
        speakers = AudioUtilities.GetSpeakers()
        if speakers is None:
            raise OSError("No default audio playback endpoint")
        yield speakers.EndpointVolume
    except comtypes.COMError as error:
        raise OSError("Core Audio unavailable") from error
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
