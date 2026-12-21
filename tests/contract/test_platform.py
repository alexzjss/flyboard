import ctypes
import io

import pytest
from PIL import Image

from flyboard.core.io import ScriptedIO
from flyboard.dsl import loads_program
from flyboard.executor import Interpreter
from flyboard.kernel import Kernel
from flyboard.perception import Observer, serialize

EXACT = "Coração “aspas” — 東京 😀"


def value(platform, name):
    return next(n.value for n in platform.snapshot() if n.name == name and n.role == "textbox")


def test_snapshot_ids_are_stable_and_delta_is_small(form):
    observer = Observer(form)
    first = observer.observe()
    assert first.delta is None and {"Nome", "E-mail", "Próximo"} <= {n.name for n in first.graph}
    assert "Enviar" not in {n.name for n in first.graph}  # hidden step is not in the graph
    assert Interpreter(form, ScriptedIO()).run(loads_program('set textbox "Nome" = "Ana"')).ok
    second = observer.observe()
    assert not second.delta.added and not second.delta.removed
    assert "textbox 'Nome' ='Ana'" in serialize(second.graph)
    assert next(n.id for n in first.graph if n.name == "Nome" and n.role == "textbox") in second.graph.nodes
    assert len(second.delta.changed) <= (2 if form.name == "browser" else 5)


def test_exact_unicode_at_caret_does_not_touch_clipboard(editor, eventually):
    if editor.name == "windows":
        sequence = ctypes.WinDLL("user32").GetClipboardSequenceNumber
        sequence.restype = ctypes.c_uint32
    else:
        def sequence():
            return None
    graph = editor.snapshot()
    assert graph.focused and "editable" in graph.focused.states
    editor.press("ctrl+a")
    before = sequence()
    editor.insert_text(EXACT)
    eventually(lambda: (node := editor.snapshot().focused) and node.value == EXACT)
    assert sequence() == before
    outcome = Kernel(editor, ScriptedIO(), cancel=getattr(editor, "cancel", None)).dictate("!")
    assert outcome.ok and outcome.layer == "direct" and not outcome.attempts and outcome.traces[0].verified
    assert editor.snapshot().focused.value == EXACT + "!"


def test_notepad_multiline_dictation_at_caret(backend, request):
    if backend != ("windows", "notepad"):
        pytest.skip("native multiline dictation is checked in Notepad")
    desktop = request.getfixturevalue("editor")
    text = EXACT + "\nSegunda linha\n\nÚltima linha"
    before = desktop.snapshot().focused
    assert "multiline" in before.states
    outcome = Kernel(desktop, ScriptedIO(), cancel=getattr(desktop, "cancel", None)).dictate(text)
    assert outcome.ok and outcome.traces[0].verified, outcome.traces
    after = desktop.snapshot().get(before.id)
    assert after.value.replace("\r\n", "\n") == text


def test_edge_multiline_dictation_replaces_selection_without_touching_clipboard(backend, request, eventually):
    if backend != ("windows", "edge"):
        pytest.skip("native textarea dictation is checked in Edge")
    desktop, page = request.getfixturevalue("edge_form")
    interpreter = Interpreter(desktop, ScriptedIO())
    assert interpreter.run(loads_program(
        'invoke button "Próximo"\nset textbox "Mensagem" = "aXz"\nfocus textbox "Mensagem"'
    )).ok
    before = desktop.snapshot().focused
    assert "multiline" in before.states
    textarea = page.locator("#msg")
    eventually(lambda: textarea.evaluate("(element) => document.activeElement === element"))
    textarea.evaluate("(element) => element.setSelectionRange(1, 2)")
    page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
    sequence = ctypes.WinDLL("user32").GetClipboardSequenceNumber
    sequence.restype = ctypes.c_uint32
    clipboard = sequence()
    text = EXACT + "\n\nÚltima linha"
    outcome = Kernel(desktop, ScriptedIO(), cancel=desktop.cancel).dictate(text)
    assert outcome.ok and outcome.traces[0].verified, outcome.traces
    assert desktop.snapshot().get(before.id).value == "a" + text + "z"
    assert textarea.input_value() == "a" + text + "z"
    caret = len(("a" + text).encode("utf-16-le")) // 2
    eventually(lambda: textarea.evaluate("(e) => [e.selectionStart, e.selectionEnd]") == [caret, caret])
    assert sequence() == clipboard


def test_screenshot_and_click_share_window_coordinates(form, eventually):
    graph = form.snapshot()
    button = next(n for n in graph if n.name == "Próximo" and n.role == "button")
    with Image.open(io.BytesIO(form.screenshot())) as image:
        assert image.format == "PNG" and image.size == graph.size
    with Image.open(io.BytesIO(form.screenshot(button.bbox))) as image:
        r = button.bbox
        assert image.size == (r.right - r.left, r.bottom - r.top)
    form.click(*button.bbox.center)
    eventually(lambda: any(n.name == "Enviar" and n.role == "button" for n in form.snapshot()))


def test_form_patterns_update_value_focus_structure_and_toggle(form):
    interpreter = Interpreter(form, ScriptedIO(), cancel=getattr(form, "cancel", None))
    run = interpreter.run(loads_program(
        'set textbox "Nome" = "Ana"\n'
        'focus textbox "E-mail"\n'
        'invoke button "Próximo" => exists button "Enviar"\n'
        'toggle checkbox "Aceito os termos" on'
    ))
    assert run.ok, run.traces
    assert all(trace.verified and trace.method == "semantic" for trace in run.traces)


def test_kill_switch_stops_before_the_next_action(form):
    kernel = Kernel(form, ScriptedIO(), cancel=getattr(form, "cancel", None))
    kernel.cancel.reset()
    original = form.set_value

    def cancel_after(node, text):
        original(node, text)
        kernel.cancel.cancel()

    form.set_value = cancel_after
    try:
        run = kernel.interpreter.run(loads_program('set textbox "Nome" = "A"\nset textbox "E-mail" = "B"'))
    finally:
        del form.set_value
    assert run.reason == "cancelled" and value(form, "E-mail") in ("", None)
