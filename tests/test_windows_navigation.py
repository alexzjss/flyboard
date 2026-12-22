from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from flyboard.core.graph import Node, UIGraph
from flyboard.core.io import ScriptedIO
from flyboard.core.safety import CancelToken
from flyboard.core.system import SystemAction, SystemResult
from flyboard.kernel import Kernel
from flyboard.platform import windows_navigation as nav, windows_system
from flyboard.platform.windows import UIAPlatform


@pytest.fixture
def desktop(monkeypatch):
    monkeypatch.setattr(nav, "_until", lambda cancel, effect, **_: effect())
    nodes = {node.id: node for node in (
        Node("window", "window", "Mozilla Firefox"),
        Node("toolbar", "toolbar", "Tabs Toolbar", parent="window"),
        Node("strip", "group", parent="toolbar"),
        Node("a", "tab", "Mozilla Support", parent="strip", states=frozenset({"selected"}),
             actions=frozenset({"invoke"})),
        Node("b", "tab", "Documentação Python", parent="strip", actions=frozenset({"invoke"})),
        Node("close", "button", "Close Tab", parent="b", actions=frozenset({"invoke"})),
    )}
    win = SimpleNamespace(window=lambda: (1, None), process_name=lambda _: "firefox.exe")
    platform = SimpleNamespace(_win=win, cancel=CancelToken(), snapshot=lambda: UIGraph(dict(nodes)))

    def invoke(node):
        if node.id == "close":
            del nodes["b"]
        else:
            for key in ("a", "b"):
                nodes[key] = replace(nodes[key], states=frozenset({"selected"} if key == node.id else {}))

    platform.invoke = Mock(side_effect=invoke)
    platform.system_action = lambda action: nav.navigate(platform, action)
    return platform


def test_firefox_tab_selection_and_close_verify_the_target(desktop):
    io = ScriptedIO([True])
    kernel = Kernel(desktop, io)
    assert kernel.command("mude para a aba documentação").ok
    assert "selected" in desktop.snapshot().get("b").states
    assert kernel.command("previous tab").ok
    assert "selected" in desktop.snapshot().get("a").states
    assert kernel.command("feche a aba documentação").ok
    assert desktop.snapshot().get("b") is None
    assert len(io.prompts) == 1


def test_tab_ambiguity_lists_options_and_does_not_invoke(desktop):
    before = desktop.snapshot()
    desktop.snapshot = lambda: UIGraph({**before.nodes, "other": replace(before.get("b"), id="other")})
    io = ScriptedIO()
    result = Kernel(desktop, io).command("switch to tab documentação")
    assert not result.ok and "Qual você quis dizer?" in io.messages[0]
    desktop.invoke.assert_not_called()


@pytest.mark.parametrize("focus_tab", [False, True])
def test_cycle_uses_the_tab_strip_nearest_the_focused_control(desktop, focus_tab):
    before = desktop.snapshot()
    other_strip = Node("other", "group", parent="window")
    other_tab = replace(before.get("a"), id="other-tab", parent="other")
    focused = Node("editor", "textbox", parent="strip", states=frozenset({"focused"}))
    snapshot = desktop.snapshot
    def snapshot_with_focus():
        nodes = {**snapshot().nodes, other_strip.id: other_strip, other_tab.id: other_tab}
        if focus_tab:
            nodes["a"] = replace(nodes["a"], states=nodes["a"].states | {"focused"})
        else:
            nodes[focused.id] = focused
        return UIGraph(nodes)

    desktop.snapshot = snapshot_with_focus
    assert nav.navigate(desktop, SystemAction.parse("cycle_tab", "next")) is SystemResult.VERIFIED
    assert desktop.invoke.call_args.args[0].id == "b"


def test_exact_tab_outside_focused_strip_beats_fuzzy_target(desktop):
    snapshot = desktop.snapshot
    exact = Node("exact", "tab", "Documentação", parent="window", states=frozenset({"selected"}))
    focused = Node("editor", "textbox", parent="strip", states=frozenset({"focused"}))
    desktop.snapshot = lambda: UIGraph({**snapshot().nodes, exact.id: exact, focused.id: focused})
    assert nav.navigate(desktop, SystemAction.parse("switch_tab", "Documentação")) is SystemResult.VERIFIED
    desktop.invoke.assert_not_called()


def test_window_close_requires_confirmation_and_verifies_disappearance(desktop):
    win = desktop._win
    win.named_windows = lambda: [(2, "Relatório - Bloco de notas")]
    win.request_close = Mock(return_value=True)
    win.user = SimpleNamespace(IsWindow=lambda _: True)
    desktop.prepare_close_window = lambda query: nav.prepare_close_window(desktop, query)
    io = ScriptedIO([False, True, True])
    kernel = Kernel(desktop, io)
    assert kernel.command("feche a janela Relatório 2025").reason == "unavailable"
    assert not io.prompts
    assert kernel.command("feche a janela Relatório - Bloco de notas!").reason == "declined"
    assert io.prompts == ["Confirmar: fechar a janela “Relatório - Bloco de notas”?"]
    win.request_close.assert_not_called()
    assert kernel.command("close window Relatório - Bloco de notas").reason == "unverified"
    win.user.IsWindow = lambda _: False
    assert kernel.command("close window Relatório - Bloco de notas").ok


def test_zen_title_fallback_is_bounded_and_only_verifies_matching_title(desktop):
    win = desktop._win
    win.process_name = lambda _: "zen.exe"
    title = ["Start — Zen"]
    win.title = lambda _: title[-1]
    desktop.snapshot = lambda: UIGraph({})
    desktop.press = Mock(side_effect=lambda _: title.append(f"Page {len(title)} — Zen"))
    assert nav.navigate(desktop, SystemAction.parse("switch_tab", "Page 2")) is SystemResult.VERIFIED
    assert desktop.press.call_count == 2
    assert nav.navigate(desktop, SystemAction.parse("switch_tab", "not present")) is SystemResult.UNVERIFIED
    assert desktop.press.call_count == 2 + nav._CYCLE_LIMIT


def test_browser_fallback_detects_duplicate_title_tab_identity(desktop):
    win = desktop._win
    win.title = lambda _: "Same — Firefox"
    current = ["a"]
    desktop.snapshot = lambda: UIGraph({current[0]: Node(current[0], "textbox", states=frozenset({"multiline"}))})
    desktop.press = lambda _: current.__setitem__(0, "b")
    assert nav.navigate(desktop, SystemAction.parse("cycle_tab", "next")) is SystemResult.VERIFIED


def test_switch_cycles_when_only_the_current_browser_tab_is_exposed(desktop):
    labels = iter([None, "Other Page", "Hidden Target"])
    tab = desktop.snapshot().get("a")
    desktop.snapshot = lambda: UIGraph({tab.id: tab})
    desktop._win.title = lambda _: "Mozilla Firefox"

    def press(key):
        nonlocal tab
        if label := next(labels):
            tab = replace(tab, id=tab.id + "-next", name=label)

    desktop.press = Mock(side_effect=press)
    assert Kernel(desktop, ScriptedIO()).command("mude para a aba Hidden Target").ok
    assert [call.args for call in desktop.press.call_args_list] == [("ctrl+tab",)] * 3
    desktop.invoke.assert_not_called()


@pytest.mark.parametrize("command,literal,site", [
    ("search for Play and Pause Music", "? Play and Pause Music", False),
    ("abra o site example.org", "https://example.org", True),
])
@pytest.mark.parametrize("changes", [True, False])
@pytest.mark.parametrize("process", ["chrome.exe", "firefox.exe", "zen.exe"])
def test_browser_search_and_site_need_navigation(monkeypatch, command, literal, site, changes, process):
    gecko = process != "chrome.exe"
    monkeypatch.setattr(windows_system, "_until", lambda cancel, check, **_: check())
    win = SimpleNamespace(window=lambda: (1, None), title=lambda _: "Results for Play and Pause Music — Zen"
                          if "enter" in keys and changes
                          else "Zen", process_name=lambda _: process)
    box = Node("address", "combobox" if gecko else "textbox", automation_id="urlbar-input",
               value="https://start.example", states=frozenset({"focused"} if gecko else {"focused", "editable"}))
    keys = []

    def press(key):
        nonlocal box
        keys.append(key)
        if key == "backspace":
            box = replace(box, value="")
        if key == "enter" and changes:
            box = replace(box, value=literal if site else "https://search.example/?q=Play+and+Pause+Music")

    def insert(text):
        nonlocal box
        assert text == literal
        box = replace(box, value=(text + "/" if site else text.removeprefix("? ")) if gecko else text)

    desktop = SimpleNamespace(_win=win, cancel=CancelToken(), snapshot=lambda: UIGraph({box.id: box}),
                              press=press, insert_text=insert, wait_settled=Mock(return_value=True))
    desktop.system_action = lambda action: UIAPlatform.system_action(desktop, action)
    result = Kernel(desktop, ScriptedIO()).command(command)
    assert result.ok is changes
    reset = ["backspace", "backspace"] if process == "zen.exe" and site else []
    assert keys == ["ctrl+l", *reset, "enter"]


@pytest.mark.parametrize("page_text", ["Resultados para Flyboard", "https://search.example/?q=Flyboard"])
def test_gecko_uses_readonly_panel_value_only_when_it_is_a_url(monkeypatch, page_text):
    monkeypatch.setattr(windows_system, "_until", lambda cancel, check, **_: check())
    win = SimpleNamespace(window=lambda: (1, None), title=lambda _: "Firefox", process_name=lambda _: "firefox.exe")
    panel = Node("panel", "group", automation_id="tabbrowser-tabpanels")
    document = Node("document", "textbox", parent=panel.id, value="https://start.example/")
    address = Node("address", "combobox", automation_id="urlbar-input", value="https://start.example/",
                   states=frozenset({"focused", "editable"}))

    def press(key):
        nonlocal document
        if key == "enter":
            document = replace(document, value=page_text)

    def insert(text):
        nonlocal address
        address = replace(address, value=text.removeprefix("? "))

    desktop = SimpleNamespace(_win=win, cancel=CancelToken(),
                              snapshot=lambda: UIGraph({node.id: node for node in (panel, document, address)}),
                              press=press, insert_text=insert)
    result = windows_system.search_browser(desktop, "Flyboard")
    assert result is (SystemResult.VERIFIED if page_text.startswith("https://") else SystemResult.UNVERIFIED)


@pytest.mark.parametrize(("process", "document_url", "error_title"), [
    ("firefox.exe", "about:neterror?e=dnsNotFound", "example.org — Firefox"),
    ("firefox.exe", None, "Problem loading page — Mozilla Firefox"),
    ("zen.exe", None, "Hmm. We’re having trouble finding that site — Zen"),
])
def test_gecko_error_page_does_not_verify_the_requested_site(monkeypatch, process, document_url, error_title):
    monkeypatch.setattr(windows_system, "_until", lambda cancel, check, **_: check())
    keys = []
    win = SimpleNamespace(window=lambda: (1, None), process_name=lambda _: process,
                          title=lambda _: error_title if "enter" in keys else "Start")
    panel = Node("panel", "group", automation_id="tabbrowser-tabpanels")
    address = Node("address", "combobox", automation_id="urlbar-input", value="https://start.example/",
                   states=frozenset({"focused", "editable"}))

    def snapshot():
        nodes = [address, panel]
        if document_url and "enter" in keys:
            nodes.append(Node("document", "textbox", parent=panel.id, value=document_url))
        return UIGraph({node.id: node for node in nodes})

    def press(key):
        nonlocal address
        keys.append(key)
        if key == "backspace":
            address = replace(address, value="")
        if key == "enter":
            address = replace(address, states=frozenset({"editable"}))

    def insert(text):
        nonlocal address
        address = replace(address, value=text)

    desktop = SimpleNamespace(_win=win, cancel=CancelToken(), snapshot=snapshot, press=press, insert_text=insert)
    assert windows_system.search_browser(desktop, "example.org", site=True) is SystemResult.UNVERIFIED
    assert keys[-1] == "enter"


def test_app_discovery_opens_only_unique_catalog_match(monkeypatch, desktop):
    monkeypatch.setattr(windows_system, "_launch_target", lambda app: app)
    launch = Mock(return_value=SystemResult.VERIFIED)
    start_search = Mock(return_value=SystemResult.VERIFIED)
    monkeypatch.setattr(windows_system, "app_action", launch)
    monkeypatch.setattr(windows_system, "search", start_search)
    desktop.system_action = lambda action: UIAPlatform.system_action(desktop, action)
    io = ScriptedIO()
    kernel = Kernel(desktop, io)
    assert kernel.command("procure o aplicativo Spotify").ok
    launch.assert_called_once_with(desktop, "spotify", True)
    assert not kernel.command("find the app Browser").ok
    assert "Brave" in io.messages[-1] and "Zen" in io.messages[-1]
    assert kernel.command("find the app Calculator").ok
    start_search.assert_called_once_with(desktop, "Calculator")
