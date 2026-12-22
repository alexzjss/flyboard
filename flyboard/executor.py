"""The interpreter: the only code path that acts on the machine.

Every layer of the router emits a Fly program; this runs it step by step:
resolve -> authorise -> act (semantic first, pixels last) -> settle -> verify.
"""
from __future__ import annotations

import math
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Protocol

from flyboard.core.graph import Node, UIGraph
from flyboard.core.io import UserIO
from flyboard.core.safety import Cancelled, CancelToken, Envelope, Risk, classify, classify_target
from flyboard.core.system import SYSTEM_OPS, SystemAction, SystemAmbiguous, SystemResult
from flyboard.dsl.ast import Program, Step, render
from flyboard.dsl.parser import dump_step
from flyboard.platform.base import ActionUnavailable, KillSwitch, Platform
from flyboard.router.model import visual_in_tree
from flyboard.verifier import FAIL, PASS, UNKNOWN, holds, intrinsic, resolve

# Failure reasons. The first three are repairable; the rest end the request.
NOT_FOUND, AMBIGUOUS, POSTCONDITION = "not_found", "ambiguous", "postcondition"
DECLINED, DENIED, CANCELLED, UNAVAILABLE = "declined", "denied", "cancelled", "unavailable"
UNVERIFIED = "unverified"
SINGLE_LINE = "single_line"  # a line break for a one-line field: it would be dropped, so nothing is written
REPAIRABLE = frozenset({NOT_FOUND, AMBIGUOUS, POSTCONDITION})


_VERBS = {"invoke": "acionar", "key": "pressionar", "set": "preencher", "type": "digitar",
          "toggle": "alternar", "open": "abrir", "volume": "ajustar volume para", "media": "controlar mídia",
          "open_app": "abrir aplicativo", "focus_app": "focar aplicativo", "search": "pesquisar",
          "search_explorer": "pesquisar no Explorador",
          "settings": "abrir Configurações", "wifi": "alterar Wi-Fi para", "wifi_connect": "conectar à rede",
          "airplane": "alterar modo avião para", "close_window": "fechar a janela", "close_tab": "fechar a aba"}
_REGROUND_TOLERANCE_PX = 4


class Grounder(Protocol):
    def ground(self, description: str, png: bytes, size: tuple[int, int]) -> tuple[int, int, float] | None:
        """Locate `description` on a screenshot: (x, y, confidence) in graph pixels, or None."""
        ...


@dataclass
class StepTrace:
    index: int
    source: str            # the step as Fly text, parameters not expanded
    ok: bool = False
    reason: str = ""
    risk: Risk = Risk.OBSERVE
    method: str = ""       # semantic | input | pixel | none
    target: str = ""       # role and name of the resolved node
    verified: bool = False  # False when a post-condition was UNKNOWN (accepted but unproven)
    confirmed: str = ""    # prompt the user approved at run time (not via a `confirm` step)
    ms: float = 0.0


@dataclass
class RunResult:
    ok: bool
    traces: list[StepTrace] = field(default_factory=list)
    failed: int | None = None
    reason: str = ""
    observations: dict[int, tuple[UIGraph, UIGraph]] = field(default_factory=dict, repr=False)

    @property
    def ms(self) -> float:
        return sum(trace.ms for trace in self.traces)


class Interpreter:
    def __init__(self, platform: Platform, io: UserIO, cancel: CancelToken | None = None,
                 grounder: Grounder | None = None, *, default_within_ms: int = 1500,
                 quiet_ms: int = 30, ground_threshold: float = 1.0) -> None:
        self.platform, self.io, self.grounder = platform, io, grounder
        self.cancel = cancel or CancelToken()
        self.default_within_ms, self.quiet_ms = default_within_ms, quiet_ms
        self.ground_threshold = ground_threshold

    def run(self, program: Program, env: Mapping[str, str] | None = None, *, start: int = 0,
            envelope: Envelope | None = None, granted: bool = False,
            approved: Mapping[int, str] | None = None) -> RunResult:
        """Run steps from `start`. Stops at the first failure; nothing is retried here.

        `granted` carries a confirmation the user already gave for the step at `start`.
        `approved` maps a step index to the id of the control the user already approved it for.
        """
        env, envelope = env or {}, envelope or Envelope()
        result = RunResult(ok=True)
        self._arm(True)
        try:
            self._run(program, env, start, envelope, granted, result, approved or {})
        finally:
            self._arm(False)
        return result

    def _arm(self, active: bool) -> None:
        if isinstance(self.platform, KillSwitch):
            self.platform.arm(active)

    def _confirm(self, prompt: str) -> bool:
        self._arm(False)  # the user may reach for the mouse to answer
        try:
            return self.io.confirm(prompt)
        finally:
            self._arm(True)

    def _run(self, program: Program, env, start: int, envelope: Envelope, granted: bool,
             result: RunResult, approved: Mapping[int, str]) -> None:
        graph = self.platform.snapshot()
        target = graph.focused  # refuse the whole program before its first step acts
        for index in range(start, len(program.steps)):
            step = program.steps[index]
            if step.op in {"set", "focus"}:
                nodes = resolve(step.selector, graph, env, step.op) if step.selector.kind != "visual" else []
                target = nodes[0] if len(nodes) == 1 else None
            elif step.op not in {"type", "confirm"}:
                break  # from here on the screen may differ: left to the check before each step
            if self._one_line(step, target, env):
                result.traces.append(StepTrace(index, dump_step(step), reason=SINGLE_LINE))
                result.ok, result.failed, result.reason = False, index, SINGLE_LINE
                return
        for index in range(start, len(program.steps)):
            step = program.steps[index]
            trace = StepTrace(index, dump_step(step))
            result.traces.append(trace)
            began = time.perf_counter()
            try:
                following = program.steps[index + 1] if index + 1 < len(program.steps) else None
                graph, granted = self._step(
                    step, env, envelope, granted, graph, trace, result.observations, following, approved)
            except Cancelled:
                trace.reason = CANCELLED
            except ActionUnavailable:
                trace.reason = UNAVAILABLE
            trace.ms = (time.perf_counter() - began) * 1000
            if not trace.ok:
                result.ok, result.failed, result.reason = False, index, trace.reason
                break

    def _step(self, step: Step, env, envelope: Envelope, granted: bool, graph: UIGraph,
              trace: StepTrace, observations: dict[int, tuple[UIGraph, UIGraph]],
              following: Step | None = None,
              approved: Mapping[int, str] | None = None) -> tuple[UIGraph, bool]:
        self.cancel.check()
        if step.op == "confirm":
            # The skill's wording is untrusted: always name the action this approval unlocks.
            prompt = render(step.text, env)
            if following is not None and following.op != "confirm":
                nodes = []
                if following.selector is not None and following.selector.kind != "visual":
                    nodes = resolve(following.selector, graph, env, following.op)
                action = self._prompt(following, nodes[0] if len(nodes) == 1 else None, env)
                if action != prompt:
                    prompt += "\n→ " + action
            trace.ok = self._confirm(prompt)
            trace.reason = "" if trace.ok else DECLINED
            return graph, trace.ok

        if step.op in SYSTEM_OPS:
            return self._system(step, env, envelope, graph, trace, observations, granted), False

        node, point, visual_confidence = None, None, None
        if step.selector is not None:
            if step.selector.kind == "visual":
                if step.op != "invoke":
                    trace.reason = UNAVAILABLE
                    return graph, False
                description = render(step.selector.name or "", env)
                if visual_in_tree(description, graph):
                    trace.reason = NOT_FOUND
                    return graph, False
                found = self._ground(description, graph)
                if found is None:
                    trace.reason = NOT_FOUND
                    return graph, False
                x, y, visual_confidence = found
                point = x, y
            else:
                nodes = resolve(step.selector, graph, env, step.op)
                if len(nodes) != 1:  # the previous step may still be rendering: settle once, look again
                    self.platform.wait_settled(self.quiet_ms, self.default_within_ms)
                    graph = self.platform.snapshot()
                    nodes = resolve(step.selector, graph, env, step.op)
                if len(nodes) != 1:
                    trace.reason = AMBIGUOUS if nodes else NOT_FOUND
                    return graph, False
                node = nodes[0]
                trace.target = f"{node.role} {node.name!r}"
                if step.op == "set" and "set_value" not in node.actions and (
                        "focus" not in node.actions or "invoke" in node.actions):
                    trace.reason = UNAVAILABLE  # a heading takes no text and a button would be pressed: never type at them
                    return graph, False
        if self._one_line(step, node if step.op == "set" else graph.focused, env):
            trace.reason = SINGLE_LINE
            return graph, False

        label = node.name if node else render((step.selector.name if step.selector else step.text) or "", env)
        trace.risk = classify_target(step.op, node, graph) if node else classify(step.op, label, graph=graph)
        if point is not None:
            x, y = point
            hit_risk = max((classify_target("invoke", hit, graph) for hit in graph
                            if ("invoke" in hit.actions or hit.role == "button")
                            and hit.bbox.left <= x < hit.bbox.right
                            and hit.bbox.top <= y < hit.bbox.bottom), default=Risk.EDIT)
            trace.risk = max(trace.risk, hit_risk)
        if trace.risk > envelope.ceiling:
            trace.reason = DENIED
            return graph, False
        named = node is not None and (approved or {}).get(trace.index) == node.id  # asked with this very control shown
        if point is not None and (visual_confidence < self.ground_threshold or trace.risk == Risk.COMMIT
                                  or trace.risk > envelope.max_risk):
            prompt = f"Clicar em {label} aqui?"
            if not self._confirm(prompt):
                trace.reason = DECLINED
                return graph, False
            trace.confirmed = prompt
            now = self.platform.snapshot()
            if now.nodes != graph.nodes or now.size != graph.size:
                trace.reason = UNAVAILABLE
                return graph, False
            found = self._ground(description, now)
            if found is None or math.dist(point, found[:2]) > _REGROUND_TOLERANCE_PX:
                trace.reason = UNAVAILABLE
                return graph, False
        elif point is None and trace.risk > envelope.max_risk and not granted and not named:
            prompt = self._prompt(step, node, env)
            if not self._confirm(prompt):
                trace.reason = DECLINED
                return graph, False
            trace.confirmed = prompt

        self.cancel.check()
        trace.method = self._act(step, node, point, env, graph)

        if point is not None:
            conditions = tuple(cond for cond in step.expect if cond.kind != "changed")
            if not any(holds(cond, graph, graph, env) == FAIL for cond in conditions):
                trace.reason = UNVERIFIED
                return self.platform.snapshot(), False
        else:
            conditions = step.expect or intrinsic(step)
        deadline = time.perf_counter() + (step.within_ms or self.default_within_ms) / 1000
        eager = True  # first look right after acting: a proven post-condition needs no quiet window
        while True:
            if not eager:
                self.platform.wait_settled(self.quiet_ms, max(1, int((deadline - time.perf_counter()) * 1000)))
            after = self.platform.snapshot()
            verdicts = [holds(cond, graph, after, env) for cond in conditions]
            if eager:
                eager = False
                if verdicts and all(verdict == PASS for verdict in verdicts):
                    trace.ok = trace.verified = True
                    observations[trace.index] = (graph, after)
                    return after, False
                continue
            if FAIL not in verdicts and (point is None or UNKNOWN not in verdicts):
                trace.ok, trace.verified = True, UNKNOWN not in verdicts
                if trace.verified:
                    observations[trace.index] = (graph, after)
                return after, False
            if time.perf_counter() >= deadline:
                trace.reason = UNVERIFIED if point is not None and UNKNOWN in verdicts else POSTCONDITION
                return self._restore(step, node, env, after), False
            self.cancel.check()
            time.sleep(0.02)

    def _system(self, step: Step, env, envelope: Envelope, graph: UIGraph, trace: StepTrace,
                observations: dict[int, tuple[UIGraph, UIGraph]], granted: bool) -> UIGraph:
        dispatch = getattr(self.platform, "system_action", None)
        try:
            action = SystemAction.parse(step.op, render(step.text or "", env))
        except (KeyError, ValueError):
            trace.reason = UNAVAILABLE
            return graph
        if dispatch is None or step.expect or step.selector is not None:
            trace.reason = UNAVAILABLE
            return graph
        trace.risk = classify(step.op, str(action.value))
        if trace.risk > envelope.ceiling:
            trace.reason = DENIED
            return graph
        close = None
        prompt = self._prompt(step, None, env)
        prepare = getattr(self.platform, "prepare_close_window", None)
        if step.op == "close_window" and prepare:
            try:
                prepared = prepare(str(action.value))
            except SystemAmbiguous as error:
                self.io.notify(f"Qual você quis dizer? {', '.join(error.choices)}.")
                prepared = None
            if prepared is None:
                trace.reason = UNAVAILABLE
                return graph
            title, close = prepared
            prompt = f"Confirmar: fechar a janela “{title}”?"
        if close or (not granted and (trace.risk == Risk.COMMIT or trace.risk > envelope.max_risk)):
            if not self._confirm(prompt):
                trace.reason = DECLINED
                return graph
            trace.confirmed = prompt
        self.cancel.check()
        try:
            result = close() if close else dispatch(action)
        except SystemAmbiguous as error:
            self.io.notify(f"Qual você quis dizer? {', '.join(error.choices)}.")
            trace.reason = UNAVAILABLE
            return graph
        if result is SystemResult.UNAVAILABLE:
            trace.reason = UNAVAILABLE
            return graph
        trace.method = "system"
        after = self.platform.snapshot()
        if result is SystemResult.VERIFIED:
            trace.ok = trace.verified = True
            observations[trace.index] = (graph, after)
        else:
            trace.reason = UNVERIFIED
        return after

    def _one_line(self, step: Step, node: Node | None, env) -> bool:
        """True (and the user is told) when the step would put a line break into a one-line field."""
        if step.op not in {"set", "type"} or node is None or "editable" not in node.states \
                or "multiline" in node.states or not set("\r\n") & set(render(step.text or "", env)):
            return False
        self.io.notify(f"“{node.name}” aceita uma linha só e o texto tem quebra de linha. Nada foi escrito.")
        return True

    def _restore(self, step: Step, node: Node | None, env, after: UIGraph) -> UIGraph:
        """A `set` that did not take: put the previous value back when the field can still be found."""
        if step.op != "set" or node is None or node.value is None or "password" in node.states:
            return after
        now = resolve(step.selector, after, env, step.op) if step.selector.kind != "visual" else []
        same = len(now) == 1 and (now[0].role, now[0].name, now[0].automation_id) == (
            node.role, node.name, node.automation_id)  # `focused` may denote another field by now
        if not same or now[0].value == node.value or "set_value" not in now[0].actions:
            return after
        try:
            self.platform.set_value(now[0], node.value)
        except ActionUnavailable:
            return after
        return self.platform.snapshot()

    def _ground(self, description: str, graph: UIGraph) -> tuple[int, int, float] | None:
        if self.grounder is None:
            return None
        found = self.grounder.ground(description, self.platform.screenshot(), graph.size)
        if not found:
            return None
        x, y, confidence = found
        if not (0 <= x < graph.size[0] and 0 <= y < graph.size[1] and math.isfinite(confidence)
                and 0 <= confidence <= 1):
            return None
        return found

    @staticmethod
    def _prompt(step: Step, node: Node | None, env) -> str:
        what = (node.name if node else "") or render(
            (step.selector.name if step.selector else step.text) or "", env)
        return f"Confirmar: {_VERBS.get(step.op, step.op)} “{what}”?"

    def _act(self, step: Step, node: Node | None, point, env, graph: UIGraph) -> str:
        p, op = self.platform, step.op
        text = render(step.text, env) if step.text is not None else ""
        if op == "wait":
            return "none"
        if op == "open":
            p.open(text)
            return "semantic"
        if op == "type":
            p.insert_text(text)
            return "input"
        if op == "key":
            p.press(text)
            return "input"
        x, y = point or node.bbox.center
        if op == "scroll":
            p.scroll(x, y, 240 if step.arg == "down" else -240)
            return "input"
        if op == "toggle" and node and ("checked" in node.states) == (step.arg == "on"):
            return "none"
        if node is not None:
            try:
                if op in {"invoke", "toggle"} and "invoke" in node.actions:
                    p.invoke(node)
                    return "semantic"
                if op == "focus" and "focus" in node.actions:
                    p.focus(node)
                    return "semantic"
                if op == "set" and "set_value" in node.actions:
                    p.set_value(node, text)
                    return "semantic"
            except ActionUnavailable:
                pass
        p.click(x, y)
        if op == "set":
            p.press("ctrl+a")
            p.insert_text(text)
        return "pixel"
