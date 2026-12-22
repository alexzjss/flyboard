import statistics
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from flyboard import config
from flyboard.core.graph import ROLES, Node, Rect, UIGraph
from flyboard.core.io import ScriptedIO
from flyboard.core.safety import CancelToken
from flyboard.dsl import loads_program
from flyboard.executor import Interpreter
from flyboard.platform import windows
from flyboard.platform.windows import (
    _KEYS,
    ROLE_MAP,
    UIAPlatform,
    _Entry,
    _Events,
    _Hooks,
    _role,
    _Tree,
    _unicode_inputs,
)


@pytest.mark.parametrize(("control_type", "role"), [
    (50000, "button"), (50004, "textbox"), (50002, "checkbox"), (50030, "textbox"),
    (50005, "link"), (50019, "tab"), (50029, "row"), (50032, "window"), (50100, "group"),
])
def test_role_map(control_type, role):
    assert set(ROLE_MAP.values()) <= ROLES
    assert _role(control_type) == role


def test_unicode_batch_uses_utf16_units_without_return_key():
    batch = _unicode_inputs("é😀\r\n")
    assert [(event.data.keyboard.vk, event.data.keyboard.scan, event.data.keyboard.flags) for event in batch] == [
        (0, 0xE9, 4), (0, 0xE9, 6),
        (0, 0xD83D, 4), (0, 0xD83D, 6), (0, 0xDE00, 4), (0, 0xDE00, 6),
        (0, 0x0A, 4), (0, 0x0A, 6),
    ]


@pytest.mark.parametrize(("property_id", "event_id"), [(30055, None), (None, 20008)])
def test_scroll_and_layout_events_refresh_descendant_geometry(property_id, event_id):
    api = Mock()
    api.GetFocusedElementBuildCache.return_value = None
    client = Mock()
    client.CreateObject.return_value = api
    uia = Mock()
    bounds = Rect(0, 0, 800, 600)

    class Handler:
        def QueryInterface(self, _):
            return self

    tree = _Tree(SimpleNamespace(window=lambda: (1, bounds)), _Events(), client, uia, OSError, Handler)
    tree.hwnd, tree.bounds, tree.root = 1, bounds, "1"
    sender = SimpleNamespace(GetCachedPropertyValue=lambda _: (2,))
    tree.entries = {
        "1": _Entry(Node("1", "window"), None, ("2",)),
        "2": _Entry(Node("2", "group", parent="1"), sender, ("3",)),
        "3": _Entry(Node("3", "button", bbox=Rect(0, 400, 40, 430), parent="2"), None, ()),
    }
    before = tree._publish("")
    tree._watch("root")

    def read(element, parent, dest):
        dest["2"] = tree.entries["2"]
        dest["3"] = _Entry(Node("3", "button", bbox=Rect(0, 100, 40, 130), parent="2"), None, ())
        return "2"

    tree.entries["2"].element = Mock()
    tree._read = Mock(side_effect=read)
    if event_id is not None:
        handler = next(call.args[-1] for call in api.AddAutomationEventHandler.call_args_list
                       if call.args[0] == event_id)
        handler.HandleAutomationEvent(sender, event_id)
    else:
        *_, handler, props, _ = api.AddPropertyChangedEventHandlerNativeArray.call_args.args
        assert property_id in props
        borrowed = SimpleNamespace(vt=3)
        handler.HandlePropertyChangedEvent(sender, property_id, borrowed)
        assert borrowed.vt == 0
    after = tree.snapshot()
    assert after.get("3").bbox.center == (20, 115)
    assert before.get("3").bbox.center == (20, 415)
    assert after.get("1") is before.get("1")
    tree._unwatch("root")
    api.RemoveAutomationEventHandler.assert_any_call(20008, "root", tree.automation)


def _mock_tree(hwnd=17):
    api = Mock()
    api.GetFocusedElementBuildCache.return_value = None
    client = Mock()
    client.CreateObject.return_value = api

    class Handler:
        def QueryInterface(self, _):
            return self

    bounds = Rect(0, 0, 800, 600)
    tree = _Tree(SimpleNamespace(window=lambda: (hwnd, bounds)), _Events(), client, Mock(), OSError, Handler)
    tree._node = lambda element, key, parent: Node(key, "group", element.name, parent=parent)
    return tree, api


def _mock_element(name, runtime=None, children=()):
    element = Mock()
    element.name = name
    element.GetCachedPropertyValue.return_value = runtime
    element.GetCachedChildren.return_value = SimpleNamespace(
        Length=len(children), GetElement=children.__getitem__,
    ) if children else None
    element.BuildUpdatedCache.return_value = element
    return element


@pytest.mark.parametrize(("framework", "automation_id", "readonly", "editable"), [
    ("Gecko", "urlbar-input", False, True),
    ("Gecko", "urlbar-input", True, False),
    ("Gecko", "other", False, False),
    ("Win32", "urlbar-input", False, False),
])
def test_only_gecko_urlbar_combobox_allows_typing(framework, automation_id, readonly, editable):
    tree, _ = _mock_tree()
    element = _mock_element("address")
    element.GetCachedPropertyValue.side_effect = {
        windows._TYPE: 50003,
        windows._FRAMEWORK: framework,
        windows._AUTOMATION_ID: automation_id,
        windows._ENABLED: True,
        windows._FOCUSED: True,
        windows._VALUE[1]: True,
        windows._READONLY: readonly,
    }.get
    element.GetCurrentPropertyValue.return_value = "gatos fofos"
    element.CachedBoundingRectangle = Rect(0, 0, 100, 20)
    node = _Tree._node(tree, element, "addr", None)
    assert node.role == "combobox"
    assert node.value == "gatos fofos"
    assert ("editable" in node.states) is editable
    assert "set_value" not in node.actions


def test_live_region_event_refreshes_new_status_text():
    tree, api = _mock_tree()
    status = _mock_element("status", (2,))
    root = _mock_element("window", (1,), (status,))
    api.ElementFromHandle.return_value = root
    before = tree.snapshot()
    updated = _mock_element("status", (2,), (_mock_element("Enviado", (3,)),))
    status.BuildUpdatedCache.return_value = updated
    event = 20024
    handler = next(call.args[-1] for call in api.AddAutomationEventHandler.call_args_list
                   if call.args[0] == event)
    handler.HandleAutomationEvent(status, event)
    after = tree.snapshot()
    assert after.get("3").name == "Enviado"
    assert after.get("1") is before.get("1")
    tree._unwatch(root)
    api.RemoveAutomationEventHandler.assert_any_call(event, root, handler)


def test_chromium_invoke_rechecks_document_when_no_status_event_arrives(monkeypatch):
    tree, api = _mock_tree()
    button = _mock_element("Enviar", (3,))
    status = _mock_element("status", (4,))
    document = _mock_element("document", (2,), (button, status))
    root = _mock_element("window", (1,), (document,))
    api.ElementFromHandle.return_value = root
    before = tree.snapshot()
    button.GetCachedPropertyValue.side_effect = {30031: True}.get
    document.GetCachedPropertyValue.side_effect = {30000: (2,), 30003: 50030, 30024: "Chrome"}.get
    pattern = Mock()
    tree._typed_pattern = Mock(return_value=pattern)
    monkeypatch.setattr(windows, "_CHROMIUM_INVOKE_RECHECK_SECONDS", 0)

    tree.act("invoke", before.get("3"))
    updated = _mock_element("status", (4,), (_mock_element("Enviado", (5,)),))
    document.BuildUpdatedCache.return_value = _mock_element("document", (2,), (button, updated))
    assert "5" not in before.nodes
    after = tree.snapshot()
    assert after.get("5").name == "Enviado"
    assert after.get("1") is before.get("1")
    assert tree.snapshot() is after
    document.BuildUpdatedCache.assert_called_once_with(tree.subtree_cache)
    pattern.Invoke.assert_called_once_with()


def test_runtime_id_fallback_is_unique_and_stable_through_refresh_and_rebuild():
    tree, api = _mock_tree()
    leaf = _mock_element("leaf", ())
    anon = _mock_element("same", children=(leaf,))
    sibling = _mock_element("same")
    native = _mock_element("native", (42, 17))
    root = _mock_element("root", children=(anon, sibling, native))
    api.ElementFromHandle.return_value = root
    before = tree.snapshot()
    root_id, first_id, leaf_id, second_id, native_id = tuple(before.nodes)
    assert native_id == "2a_11"
    assert before.get(first_id).parent == root_id and before.get(leaf_id).parent == first_id
    assert before.get(second_id).parent == root_id

    leaf.name = "refreshed"
    tree.events.mark(first_id, subtree=True)
    incremental = tree.snapshot()
    assert tuple(incremental.nodes) == tuple(before.nodes)
    assert incremental.get(leaf_id).name == "refreshed"

    sibling.name = "changed"
    handler = api.AddPropertyChangedEventHandlerNativeArray.call_args.args[3]
    handler.HandlePropertyChangedEvent(sibling, 30005, SimpleNamespace(vt=0))
    rebuilt = tree.snapshot()
    assert tuple(rebuilt.nodes) == tuple(before.nodes)
    assert rebuilt.get(second_id).name == "changed"


def test_navigation_refresh_reacquires_tree_and_watch_on_same_hwnd():
    tree, api = _mock_tree()
    old_child = _mock_element("previous page", (2,))
    old_root = _mock_element("window", (1,), (old_child,))
    new_root = _mock_element("window", (1,), (_mock_element("next page", (3,)),))
    api.ElementFromHandle.side_effect = (old_root, new_root)
    before = tree.snapshot()
    assert before.get("2").name == "previous page"

    old_child.BuildUpdatedCache.side_effect = OSError(-2147220991, "subscriber disconnected")
    tree.events.mark("2")
    after = tree.snapshot()

    assert tuple(after.nodes) == ("1", "3")
    assert after.get("3").name == "next page"
    assert tree.snapshot() is after
    assert api.ElementFromHandle.call_count == 2
    api.RemoveStructureChangedEventHandler.assert_called_once_with(old_root, tree.structure)
    assert api.AddStructureChangedEventHandler.call_args.args[0] is new_root


@pytest.mark.parametrize("cancel_after_batch", [1, 2])
def test_cancel_between_pixel_set_batches_stops_remaining_input(cancel_after_batch):
    desktop = UIAPlatform.__new__(UIAPlatform)
    desktop.cancel = CancelToken()
    desktop._closed = False
    desktop._hwnd, desktop._bounds = 1, Rect(0, 0, 800, 600)
    desktop._events = _Events()
    desktop._hooks = Mock()
    desktop._win = Mock()
    desktop._win.window.return_value = desktop._hwnd, desktop._bounds
    node = Node("field", "textbox", "Nome", Rect(0, 0, 100, 30), value="",
                actions=frozenset({"focus"}), states=frozenset({"editable"}))
    desktop.snapshot = Mock(return_value=UIGraph({node.id: node}))

    def send(batch):
        if desktop._win.send.call_count == cancel_after_batch:
            desktop.cancel.cancel()

    desktop._win.send.side_effect = send
    run = Interpreter(desktop, ScriptedIO(), desktop.cancel).run(loads_program('set textbox "Nome" = "Ana"'))
    assert run.reason == "cancelled"
    assert desktop._win.send.call_count == cancel_after_batch


def test_incremental_snapshot_latency(benchmark_window, eventually):
    """Measure SetValue return to an observable Edge value, including UIA delivery and poll waits.

    This is not just Python tree-build time: the provider can still return the old value
    after SetValue returns, and the focused textbox requires live Value/TextPattern reads.
    """
    desktop = benchmark_window
    graph = desktop.snapshot()
    assert 250 <= len(graph) <= 350
    field = next(node for node in graph if node.name == "Nome" and node.role == "textbox")
    untouched = next(node for node in graph if node.name == "Benchmark 0")
    elapsed = []
    for i in range(55):
        value = f"Ana {i}"
        desktop.set_value(field, value)
        began = time.perf_counter()

        def updated(expected=value):
            after = desktop.snapshot()
            return after if after.get(field.id).value == expected else None

        after = eventually(updated, interval=0.001)
        duration = (time.perf_counter() - began) * 1000
        assert after.get(untouched.id) is untouched  # no full rebuild
        if i >= 5:
            elapsed.append(duration)
    median = statistics.median(elapsed)
    print(f"Edge UIA incremental snapshot: nodes={len(graph)} samples={len(elapsed)} p50_ms={median:.3f}")
    assert median <= 10


def test_only_armed_physical_pointer_movement_cancels_but_pause_always_does():
    hooks = _Hooks.__new__(_Hooks)
    hooks.win = SimpleNamespace(cursor=lambda: (-50, 10), kernel=SimpleNamespace(GetTickCount=lambda: 100))
    hooks.cancel = CancelToken()
    hooks.stop_key = _KEYS[config.STOP]
    hooks._lock = threading.Lock()
    desktop = UIAPlatform.__new__(UIAPlatform)
    desktop._hooks = hooks

    assert hooks.stop_key == 0x13  # VK_PAUSE
    desktop.arm(False)
    hooks._mouse(-20, 10, 0, 97)
    hooks._keyboard(0x13, 0x10, 97)
    assert not hooks.cancel.cancelled

    hooks._keyboard(0x13, 0, 97)
    assert hooks.cancel.cancelled
    hooks.cancel.reset()
    desktop.arm(True)
    hooks._mouse(-48, 10, 0, 97)
    hooks._mouse(0, 10, 1, 97)
    hooks._mouse(1, 10, 0, 97)
    assert not hooks.cancel.cancelled
    hooks._mouse(5, 10, 0, 97)
    assert hooks.cancel.cancelled

    hooks.cancel.reset()
    desktop.arm(False)
    hooks._mouse(20, 10, 0, 97)
    assert not hooks.cancel.cancelled


@pytest.mark.windows_desktop
@pytest.mark.skipif(sys.platform != "win32", reason="physical input hooks require Windows")
def test_physical_kill_switch(capsys):
    token = CancelToken()
    desktop = UIAPlatform(cancel=token)
    try:
        desktop.snapshot()
        token.reset()
        desktop.press(config.STOP)
        assert not token._event.wait(0.1), "injected input must not cancel"
        for source, instruction in (("keyboard", "press Pause without moving the mouse"),
                                    ("mouse", "move the physical mouse")):
            desktop.arm(source == "mouse")
            desktop._hooks.last_cancel = None
            token.reset()
            with capsys.disabled():
                print(f"Now {instruction} (you have 20 seconds).", flush=True)
                assert token._event.wait(20)
            notified = desktop._hooks.last_cancel
            deadline = time.perf_counter() + 0.15
            while notified is None and time.perf_counter() < deadline:
                time.sleep(0.001)
                notified = desktop._hooks.last_cancel
            assert notified is not None
            observed, latency = notified
            with capsys.disabled():
                print(f"Windows physical hook: source={observed} event_to_cancel_ms={latency}")
            assert observed == source
            assert latency <= 50
    finally:
        desktop.close()
