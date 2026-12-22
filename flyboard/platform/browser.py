"""Chromium as a fake desktop: the reference backend for automated tests on any OS.

One page plays the foreground window. `invoke`/`set_value`/`focus` go through DOM APIs (the analogue
of UIA patterns); `insert_text`/`press`/`click`/`scroll` go through real input events.
"""
from __future__ import annotations

import os
import time
from collections.abc import Mapping

from flyboard.core.graph import ROLES, Node, Rect, UIGraph, norm
from flyboard.platform.base import ActionUnavailable

_JS = r"""
(args) => {
  const F = window.__fb ??= (() => {
    const f = {seq: 0, ids: new WeakMap(), byId: new Map(), last: performance.now()};
    const touch = () => { f.last = performance.now(); };
    new MutationObserver(touch).observe(document, {subtree: true, childList: true, attributes: true, characterData: true});
    for (const e of ['input', 'change', 'focusin', 'focusout', 'scroll', 'click']) document.addEventListener(e, touch, true);
    return f;
  })();
  if (args.op === 'idle') return performance.now() - F.last;
  if (args.op !== 'snapshot') {
    const el = F.byId.get(args.id);
    if (!el || !el.isConnected) return 'stale';
    if (args.op === 'invoke') {
      if (el.getAttribute('role') === 'option' && !el.matches(':disabled, [aria-disabled="true"]')) {
        const {left, top, width, height} = el.getBoundingClientRect();
        const event = {bubbles: true, cancelable: true, composed: true, button: 0,
          clientX: left + width / 2, clientY: top + height / 2};
        const pointer = {...event, pointerId: 1, pointerType: 'mouse', isPrimary: true};
        const mouse = el.dispatchEvent(new PointerEvent('pointerdown', {...pointer, buttons: 1}));
        if (mouse && el.isConnected) el.dispatchEvent(new MouseEvent('mousedown', {...event, buttons: 1}));
        if (el.isConnected) el.dispatchEvent(new PointerEvent('pointerup', pointer));
        if (mouse && el.isConnected) el.dispatchEvent(new MouseEvent('mouseup', event));
      }
      if (el.isConnected) el.click();
    }
    else if (args.op === 'focus') el.focus();
    else if (args.op === 'set') {
      el.focus();
      if (el.isContentEditable) el.textContent = args.text;
      else if (!('value' in el)) return 'unsupported';
      else {
        const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype
          : el instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
        Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, args.text);
      }
      el.dispatchEvent(new InputEvent('input', {bubbles: true}));
      el.dispatchEvent(new Event('change', {bubbles: true}));
    }
    F.last = performance.now();
    return 'ok';
  }
  const roles = new Set(args.roles);
  const tags = {BUTTON: 'button', TEXTAREA: 'textbox', SELECT: 'combobox', IMG: 'image', CANVAS: 'canvas',
    DIALOG: 'dialog', TABLE: 'table', TR: 'row', TD: 'cell', TH: 'cell', UL: 'list', OL: 'list', LI: 'listitem',
    OUTPUT: 'status', H1: 'heading', H2: 'heading', H3: 'heading', H4: 'heading', H5: 'heading', H6: 'heading'};
  const inputs = {checkbox: 'checkbox', radio: 'radio', button: 'button', submit: 'button', reset: 'button', range: 'slider'};
  const leafy = new Set(['button', 'link', 'menuitem', 'tab', 'heading', 'checkbox', 'radio', 'text', 'cell', 'listitem', 'status']);
  const ownText = el => Array.from(el.childNodes).filter(n => n.nodeType === 3).map(n => n.textContent).join(' ').replace(/\s+/g, ' ').trim();
  const out = [{id: 'w0', role: 'window', name: document.title, bbox: [0, 0, innerWidth, innerHeight], parent: null,
    value: null, states: document.hasFocus() ? [] : [], actions: [], automation_id: ''}];
  const emitted = new Map();  // element -> role
  F.byId = new Map();
  for (const el of document.body ? document.body.querySelectorAll('*') : []) {
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height || getComputedStyle(el).visibility !== 'visible') continue;
    const tag = el.tagName;
    if (tag === 'LABEL' || tag === 'OPTION' || tag === 'SCRIPT' || tag === 'STYLE') continue;
    let parent = el.parentElement;
    while (parent && !emitted.has(parent)) parent = parent.parentElement;
    const explicit = el.getAttribute('role');
    let role = roles.has(explicit) ? explicit
      : tag === 'INPUT' ? (el.type === 'hidden' ? null : inputs[el.type] ?? 'textbox')
      : tag === 'A' && el.hasAttribute('href') ? 'link'
      : el.isContentEditable && !el.parentElement?.isContentEditable ? 'textbox'
      : tags[tag] ?? (el.getAttribute('aria-label') ? 'group' : null);
    const text = ownText(el);
    if (!role && text && !(parent && leafy.has(emitted.get(parent)))) role = 'text';
    if (!role) continue;
    const nativeButton = (tag === 'BUTTON' || (tag === 'INPUT' && inputs[el.type] === 'button'))
      && (role === 'switch' || role === 'option');
    const host = el.isContentEditable && !el.parentElement?.isContentEditable;  // editable whatever its ARIA role
    const editable = (host || (role === 'textbox' && (el.isContentEditable || tag === 'INPUT' || tag === 'TEXTAREA'))) && !el.readOnly && !el.disabled;
    const password = el.type === 'password';
    const name = (el.getAttribute('aria-label') || el.labels?.[0]?.innerText
      || (tag === 'INPUT' && inputs[el.type] === 'button' ? el.value : '')
      || ((leafy.has(role) || nativeButton) && role !== 'status' && !host ? el.innerText : '')
      || el.getAttribute('placeholder') || el.getAttribute('alt') || el.getAttribute('title') || '')
      .replace(/\s+/g, ' ').trim().slice(0, 200);
    const value = password ? null
      : role === 'textbox' || host ? ('value' in el ? el.value : el.innerText)  // an editable's text is its value, not its name
      : role === 'combobox' || role === 'slider' ? String(el.value ?? '')
      : role === 'status' ? (el.value ?? el.innerText) : null;
    const style = getComputedStyle(el);
    const scrollable = el.scrollHeight > el.clientHeight + 1 && /auto|scroll/.test(style.overflowY);
    const clickable = nativeButton || ['button', 'link', 'menuitem', 'tab', 'checkbox', 'radio'].includes(role);
    const states = [
      el === document.activeElement && 'focused', (el.disabled || el.getAttribute('aria-disabled') === 'true') && 'disabled',
      (el.checked === true || el.getAttribute('aria-checked') === 'true') && 'checked',
      el.getAttribute('aria-expanded') === 'true' && 'expanded',
      (el.selected === true || el.getAttribute('aria-selected') === 'true') && 'selected',
      editable && 'editable', (tag === 'TEXTAREA' || el.isContentEditable) && 'multiline', password && 'password',
      (r.bottom <= 0 || r.right <= 0 || r.top >= innerHeight || r.left >= innerWidth) && 'offscreen',
    ].filter(Boolean);
    const actions = [clickable && 'invoke', editable && 'set_value', (role === 'checkbox' || role === 'radio') && 'toggle',
      (clickable || editable || el.tabIndex >= 0) && 'focus', scrollable && 'scroll'].filter(Boolean);
    let id = F.ids.get(el);
    if (!id) F.ids.set(el, id = 'n' + (++F.seq));
    F.byId.set(id, el);
    emitted.set(el, role);
    out.push({id, role, name, bbox: [r.left, r.top, r.right, r.bottom].map(Math.round), parent: parent ? F.ids.get(parent) : 'w0',
      value, states, actions, automation_id: el.id || ''});
  }
  return {nodes: out, size: [innerWidth, innerHeight]};
}
"""
_KEYS = {"ctrl": "Control", "control": "Control", "alt": "Alt", "shift": "Shift", "win": "Meta",
         "cmd": "Meta", "meta": "Meta", "enter": "Enter", "return": "Enter", "esc": "Escape",
         "escape": "Escape", "tab": "Tab", "backspace": "Backspace", "delete": "Delete",
         "space": "Space", "up": "ArrowUp", "down": "ArrowDown", "left": "ArrowLeft",
         "right": "ArrowRight", "home": "Home", "end": "End", "pageup": "PageUp",
         "pagedown": "PageDown"}


class BrowserPlatform:
    name = "browser"

    def __init__(self, page, apps: Mapping[str, str] | None = None, owned=()) -> None:
        self.page = page
        self.apps = {norm(key): url for key, url in (apps or {}).items()}
        self._owned = owned
        self._epoch = 0

    @classmethod
    def launch(cls, url: str | None = None, *, apps: Mapping[str, str] | None = None,
               headless: bool = True, executable_path: str | None = None,
               viewport: tuple[int, int] = (1024, 768)) -> BrowserPlatform:
        from playwright.sync_api import sync_playwright
        playwright = sync_playwright().start()
        browser = playwright.chromium.launch(
            headless=headless, executable_path=executable_path or os.environ.get("FLYBOARD_BROWSER"))
        page = browser.new_page(viewport={"width": viewport[0], "height": viewport[1]})
        if url:
            page.goto(url)
        return cls(page, apps, owned=(browser, playwright))

    def close(self) -> None:
        for resource in self._owned:
            (resource.close if hasattr(resource, "close") else resource.stop)()
        self._owned = ()

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _call(self, **args):
        for attempt in (0, 1):
            try:
                return self.page.evaluate(_JS, args)
            except Exception as error:  # navigation destroys the JS context; retry on the new document
                if attempt or "context" not in str(error).lower():
                    raise
                self.page.wait_for_load_state("domcontentloaded")

    def snapshot(self) -> UIGraph:
        data = self._call(op="snapshot", roles=sorted(ROLES))
        self._epoch += 1
        nodes = {}
        for raw in data["nodes"]:
            nodes[raw["id"]] = Node(
                id=raw["id"], role=raw["role"], name=raw["name"], bbox=Rect(*raw["bbox"]),
                parent=raw["parent"], value=raw["value"], states=frozenset(raw["states"]),
                actions=frozenset(raw["actions"]), automation_id=raw["automation_id"])
        return UIGraph(nodes, tuple(data["size"]), self._epoch)

    def app_context(self) -> tuple[int, str, str]:
        return id(self.page), "chromium", self.page.title()

    def wait_settled(self, quiet_ms: int = 30, timeout_ms: int = 1500) -> bool:
        deadline = time.perf_counter() + timeout_ms / 1000
        while True:
            idle = self._call(op="idle")
            if idle >= quiet_ms:
                return True
            if time.perf_counter() >= deadline:
                return False
            time.sleep(min(quiet_ms - idle, 20) / 1000)

    def screenshot(self, region: Rect | None = None) -> bytes:
        clip = region and {"x": region.left, "y": region.top, "width": region.right - region.left,
                           "height": region.bottom - region.top}
        return self.page.screenshot(clip=clip or None, animations="disabled")

    def open(self, target: str) -> None:
        url = self.apps.get(norm(target)) or (target if "://" in target else None)
        if not url:
            raise ActionUnavailable(f"unknown app {target!r}")
        self.page.goto(url)

    def _dom(self, op: str, node: Node, **extra) -> None:
        if self._call(op=op, id=node.id, **extra) != "ok":
            raise ActionUnavailable(f"{op} unavailable on node {node.id}")

    def invoke(self, node: Node) -> None:
        self._dom("invoke", node)

    def set_value(self, node: Node, text: str) -> None:
        self._dom("set", node, text=text)

    def focus(self, node: Node) -> None:
        self._dom("focus", node)

    def insert_text(self, text: str) -> None:
        self.page.keyboard.insert_text(text)

    def press(self, keys: str) -> None:
        self.page.keyboard.press("+".join(
            _KEYS.get(key, key.upper() if key[:1] == "f" and key[1:].isdigit() else key)
            for key in keys.lower().split("+")))

    def click(self, x: int, y: int, button: str = "left", count: int = 1) -> None:
        self.page.mouse.click(x, y, button=button, click_count=count)

    def scroll(self, x: int, y: int, dy: int) -> None:
        self.page.mouse.move(x, y)
        self.page.mouse.wheel(0, dy)
