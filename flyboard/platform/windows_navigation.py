"""Verified tab and window actions on the Windows desktop."""
from __future__ import annotations

from flyboard.core.graph import norm
from flyboard.core.system import SystemAction, SystemAmbiguous, SystemOp, SystemResult
from flyboard.platform.base import ActionUnavailable
from flyboard.platform.windows_system import BROWSER_PROCESSES, _until
from flyboard.router.rules import similarity

_CLOSE_LABELS = {"close", "close tab", "fechar", "fechar aba", "fechar guia"}
_CYCLE_LIMIT = 12


def _match(query, candidates):
    ranked = sorted(((similarity(query, name), key, name) for key, name in candidates),
                    key=lambda item: -item[0])
    if not ranked or ranked[0][0] < .68:
        return None
    matches = [(key, name) for score, key, name in ranked if score >= max(.68, ranked[0][0] - .08)]
    if len(matches) > 1:
        raise SystemAmbiguous(tuple(name for _, name in matches[:5]))
    return matches[0][0]


def _tabs(graph):
    return [node for node in graph if node.role == "tab" and not {"disabled", "offscreen"} & node.states]


def _focused_tabs(graph, tabs):
    focus = graph.focused
    if not focus or len({tab.parent for tab in tabs}) < 2:
        return tabs
    ancestors = [focus, *graph.ancestors(focus)]
    if tab := next((node for node in ancestors if node in tabs), None):
        return [node for node in tabs if node.parent == tab.parent]

    def distance(tab):
        return min((i + j + 1 for i, node in enumerate(ancestors)
                    for j, parent in enumerate(graph.ancestors(tab)) if node.id == parent.id), default=999)

    nearest = min(map(distance, tabs))
    return [tab for tab in tabs if distance(tab) == nearest]


def prepare_close_window(platform, query):
    win = platform._win
    windows = win.named_windows()
    exact = [(hwnd, title) for hwnd, title in windows if norm(query) == norm(title)]
    if not exact:
        query = query.rstrip(" .!?…\t\r\n")
        exact = [(hwnd, title) for hwnd, title in windows if norm(query) == norm(title)]
    if len(exact) != 1:
        suggestions = [title for _, title in windows if similarity(query, title) >= .68]
        if suggestions:
            raise SystemAmbiguous(tuple(suggestions[:5]))
        return None
    hwnd, title = exact[0]

    def close():
        platform.cancel.check()
        if (hwnd, title) not in win.named_windows() or not win.request_close(hwnd):
            return SystemResult.UNAVAILABLE
        return (SystemResult.VERIFIED if _until(platform.cancel, lambda: not win.user.IsWindow(hwnd))
                else SystemResult.UNVERIFIED)

    return title, close


def _window(platform, action):
    win, query = platform._win, str(action.value)
    if action.op is SystemOp.CLOSE_WINDOW:
        prepared = prepare_close_window(platform, query)
        return prepared[1]() if prepared else SystemResult.UNAVAILABLE
    target = _match(query, win.named_windows())
    if target is None:
        return SystemResult.UNAVAILABLE
    platform.cancel.check()
    win.activate(target)
    return (SystemResult.VERIFIED if _until(platform.cancel, lambda: win.window()[0] == target)
            else SystemResult.UNVERIFIED)


def _browser_cycle(platform, action, hwnd):
    win = platform._win
    if win.process_name(hwnd) not in BROWSER_PROCESSES or action.op is SystemOp.CLOSE_TAB:
        return SystemResult.UNAVAILABLE

    def selected():
        if win.window()[0] != hwnd:
            return None
        graph = platform.snapshot()
        tabs = tuple(node for node in _tabs(graph) if "selected" in node.states)
        identity = tuple(node.id for node in tabs)
        if not identity:
            identity = tuple(node.id for node in graph if node.role == "textbox" and "multiline" in node.states
                             and not {"offscreen", "editable"} & node.states)
        if win.window()[0] == hwnd:
            return win.title(hwnd), identity, tabs[0].name if len(tabs) == 1 else ""

    def matches(state):
        return any(_match(str(action.value), [(True, label)]) for label in (state[2], state[0]) if label)

    start = selected()
    if not start:
        return SystemResult.UNAVAILABLE
    if action.op is SystemOp.SWITCH_TAB and matches(start):
        return SystemResult.VERIFIED
    limit = _CYCLE_LIMIT if action.op is SystemOp.SWITCH_TAB else 1
    key = "ctrl+shift+tab" if action.op is SystemOp.CYCLE_TAB and action.value == "previous" else "ctrl+tab"
    try:
        for _ in range(limit):
            if not (previous := selected()):
                break
            if action.op is SystemOp.SWITCH_TAB and matches(previous):
                return SystemResult.VERIFIED
            platform.press(key)
            changed = _until(platform.cancel, lambda: (
                state if (state := selected()) and (state[0] != previous[0]
                         or (state[1] and previous[1] and state[1] != previous[1])) else None
            ), seconds=.35)
            if not changed:
                continue
            if changed == start:
                break
            if action.op is SystemOp.CYCLE_TAB or matches(changed):
                return SystemResult.VERIFIED
    except ActionUnavailable:
        pass
    return SystemResult.UNVERIFIED


def navigate(platform, action: SystemAction) -> SystemResult:
    if action.op in {SystemOp.SWITCH_WINDOW, SystemOp.CLOSE_WINDOW}:
        return _window(platform, action)
    hwnd, _ = platform._win.window()
    graph = platform.snapshot()
    if not hwnd or platform._win.window()[0] != hwnd:
        return SystemResult.UNAVAILABLE
    tabs = _tabs(graph)
    if not tabs and not any(node.role == "tab" for node in graph):
        return _browser_cycle(platform, action, hwnd)
    focused_tabs = _focused_tabs(graph, tabs)
    if action.op is SystemOp.CYCLE_TAB:
        tabs = focused_tabs
        selected = [node for node in tabs if "selected" in node.states]
        if len(selected) != 1:
            return SystemResult.UNAVAILABLE
        group = [node for node in tabs if node.parent == selected[0].parent]
        if len(group) < 2:
            return SystemResult.UNVERIFIED
        offset = 1 if action.value == "next" else -1
        target = group[(group.index(selected[0]) + offset) % len(group)]
    else:
        query = str(action.value)
        exact = [node for node in tabs if norm(query) == norm(node.name)]
        target = graph.get(_match(query, ((node.id, node.name) for node in (exact or focused_tabs))))
        if target is None:
            return _browser_cycle(platform, action, hwnd)

    close = action.op is SystemOp.CLOSE_TAB
    control = target
    if close:
        controls = [node for node in graph if node.role == "button" and norm(node.name) in _CLOSE_LABELS
                    and "invoke" in node.actions and target in graph.ancestors(node)]
        if len(controls) != 1:
            return SystemResult.UNAVAILABLE
        control = controls[0]
    elif "selected" in target.states:
        return SystemResult.VERIFIED
    if "invoke" not in control.actions or platform._win.window()[0] != hwnd:
        return SystemResult.UNAVAILABLE
    platform.cancel.check()
    platform.invoke(control)

    def effect():
        if platform._win.window()[0] != hwnd:
            return False
        fresh = platform.snapshot()
        if platform._win.window()[0] != hwnd:
            return False
        node = fresh.get(target.id)
        return node is None if close else node is not None and "selected" in node.states

    return SystemResult.VERIFIED if _until(platform.cancel, effect) else SystemResult.UNVERIFIED
