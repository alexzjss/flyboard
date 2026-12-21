import subprocess
import sys
import time
from pathlib import Path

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


def eventually(check, timeout=10):
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        if result := check():
            return result
        time.sleep(0.02)
    pytest.fail("the expected UI state did not appear")


@pytest.fixture(name="eventually")
def eventually_fixture():
    return eventually


@pytest.fixture(scope="module")
def edge_path():
    import os

    candidates = (Path(os.environ[key]) / "Microsoft/Edge/Application/msedge.exe"
                  for key in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA") if key in os.environ)
    edge = next((path for path in candidates if path.is_file()), None)
    if edge is None:
        pytest.fail("Microsoft Edge must be installed to run the Windows contract")
    return edge


def edge_page(platform, executable, profile, target):
    process = subprocess.Popen([str(executable), f"--user-data-dir={profile}", "--no-first-run",
                                "--force-renderer-accessibility", f"--app={target}"])
    try:
        eventually(lambda: any(n.name == "Nome" and n.role == "textbox" for n in platform.snapshot()), 30)
        yield platform
    finally:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], check=False, capture_output=True)
        process.wait(timeout=10)


@pytest.fixture
def form(backend, request, tmp_path):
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
    desktop = create(name)
    try:
        yield from edge_page(desktop, request.getfixturevalue("edge_path"), tmp_path / "edge", PAGE.as_uri())
    finally:
        desktop.close()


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

    document = tmp_path / f"flyboard-contract-{tmp_path.name}.txt"
    document.touch()
    desktop = create(name)
    try:
        subprocess.Popen(["notepad.exe", str(document)])

        def open_editor():
            graph = desktop.snapshot()
            return graph.focused if any(document.stem in n.name for n in graph) and graph.focused else None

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
def benchmark_window(backend, request, tmp_path):
    name, app = backend
    if (name, app) != ("windows", "edge"):
        pytest.skip("the incremental latency target is measured in Windows Edge")
    desktop = create(name)
    try:
        yield from edge_page(desktop, request.getfixturevalue("edge_path"),
                             tmp_path / "edge-benchmark", PAGE.as_uri() + "?bench=1")
    finally:
        desktop.close()
