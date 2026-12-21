import ctypes
import subprocess
import sys
import time
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import Path
from uuid import uuid4

import pytest

from flyboard.platform import create

PAGE = Path(__file__).resolve().parents[1] / "pages" / "form.html"


def pytest_generate_tests(metafunc):
    if "backend" in metafunc.fixturenames:
        name = metafunc.config.getoption("--platform")
        apps = ("form",) if name == "browser" else ("edge", "notepad")
        cases = [pytest.param((name, app), id=f"{name}-{app}", marks=pytest.mark.skipif(
            name == "windows" and sys.platform != "win32", reason="Windows UI Automation requires Windows"))
            for app in apps]
        metafunc.parametrize("backend", cases)


def pytest_collection_modifyitems(config, items):
    skip = pytest.mark.skip(reason="select --platform=windows to run the Windows desktop checks")
    for item in items:
        if config.getoption("--platform") != "windows" and item.get_closest_marker("windows_desktop"):
            item.add_marker(skip)


def pytest_configure(config):
    config.addinivalue_line("markers", "windows_desktop: native Windows desktop check")


def eventually(check, timeout=10, interval=0.02):
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        if result := check():
            return result
        time.sleep(interval)
    pytest.fail("the expected UI state did not appear")


def activate_window(title_fragment):
    user = ctypes.windll.user32
    handles = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def collect(hwnd, _):
        if user.IsWindowVisible(hwnd) and (length := user.GetWindowTextLengthW(hwnd)):
            title = ctypes.create_unicode_buffer(length + 1)
            user.GetWindowTextW(hwnd, title, len(title))
            if title_fragment in title.value:
                handles.append(hwnd)
        return True

    user.EnumWindows(collect, 0)
    if handles and user.GetForegroundWindow() not in handles:
        user.SetForegroundWindow(handles[0])
        if user.GetForegroundWindow() not in handles:
            user.keybd_event(0x12, 0, 0, 0)
            user.keybd_event(0x12, 0, 2, 0)
            user.SetForegroundWindow(handles[0])
    return next((hwnd for hwnd in handles if hwnd == user.GetForegroundWindow()), None)


@pytest.fixture(name="eventually")
def eventually_fixture():
    return eventually


@contextmanager
def edge_page(platform, target):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright, playwright.chromium.launch(
        channel="msedge", headless=False,
        args=["--force-renderer-accessibility", "--disable-features=Translate,msEdgeTranslate"],
    ) as browser:
        page = browser.new_page(no_viewport=True)
        page.goto(target)
        title = f"Flyboard contract {uuid4().hex}"
        page.evaluate("(title) => { document.title = title; }", title)
        page.bring_to_front()
        eventually(lambda: activate_window(title))
        eventually(lambda: any(n.name == "Nome" and n.role == "textbox" for n in platform.snapshot()))
        yield page


@pytest.fixture
def edge_form():
    desktop = create("windows")
    try:
        with edge_page(desktop, PAGE.as_uri()) as page:
            yield desktop, page
    finally:
        desktop.close()


@pytest.fixture
def form(backend, request):
    name, app = backend
    if app == "notepad":
        pytest.skip("multi-control HTML form contract applies to Chromium and Edge")
    if name == "browser":
        desktop = create(name, url=PAGE.as_uri())
        try:
            yield desktop
        finally:
            desktop.close()
        return
    desktop, _ = request.getfixturevalue("edge_form")
    yield desktop


@pytest.fixture
def editor(backend, request, tmp_path):
    name, app = backend
    if app != "notepad":
        desktop = request.getfixturevalue("form")
        node = next(n for n in desktop.snapshot() if n.name == "Nome" and n.role == "textbox")
        desktop.focus(node)
        eventually(lambda: (focused := desktop.snapshot().focused) and focused.id == node.id)
        yield desktop
        return

    document = tmp_path / f"flyboard-contract-{uuid4().hex}.txt"
    document.touch()
    desktop = create(name)
    try:
        subprocess.Popen(["notepad.exe", str(document)])

        def open_editor():
            if not activate_window(document.stem):
                return None
            graph = desktop.snapshot()
            field = next((n for n in graph if n.role == "textbox" and "editable" in n.states), None)
            if field and graph.focused != field:
                desktop.focus(field)
                return None
            return field

        assert eventually(open_editor, 30).role == "textbox"
        yield desktop
    finally:
        try:
            graph = desktop.snapshot()
            if any(document.stem in n.name for n in graph):
                desktop.press("ctrl+s")
                desktop.press("alt+f4")
        finally:
            desktop.close()


@pytest.fixture
def benchmark_window(backend):
    name, app = backend
    if (name, app) != ("windows", "edge"):
        pytest.skip("the incremental latency target is measured in Windows Edge")
    desktop = create(name)
    try:
        with edge_page(desktop, PAGE.as_uri() + "?bench=1"):
            yield desktop
    finally:
        desktop.close()
