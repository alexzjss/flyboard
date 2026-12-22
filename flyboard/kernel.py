"""The kernel wires the modules into the three request paths: dictation, command, composition."""
from __future__ import annotations

import re
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol

from flyboard.core.io import UserIO
from flyboard.core.safety import CancelToken, Envelope, Risk, classify_target
from flyboard.core.system import SYSTEM_OPS
from flyboard.dsl import Program, Selector, Step, render, substitute
from flyboard.executor import REPAIRABLE, UNVERIFIED, Grounder, Interpreter, RunResult, StepTrace
from flyboard.verifier import resolve
from flyboard.journal import Journal
from flyboard.platform.base import Platform
from flyboard.router import (
    Attempt,
    Layer,
    ModelLayer,
    PolicyModel,
    Proposal,
    Request,
    Router,
    RuleLayer,
    VisualLayer,
)
from flyboard.router.next_step import InAppLoop, NextStepPolicy, Trajectories, in_app_goal
from flyboard.skills import SkillLayer, SkillStore, compile_skill, patch
from flyboard.skills.compiler import learned_steps
from flyboard.speech import COMMAND, COMPOSE, CONTINUOUS, DICTATION, Utterance, format_dictation


class Writer(Protocol):
    def write(self, request: str, context: str) -> str | None:
        """Draft text for a composition request. `context` is the focused field's current value."""
        ...


@dataclass
class Outcome:
    ok: bool
    mode: str
    layer: str = ""           # direct | L0 | L1 | L2 | L2v | "" (nobody could do it: L4)
    reason: str = ""
    ms: float = 0.0           # request received -> last step verified
    route_ms: float = 0.0
    skill: str = ""           # skill replayed or compiled
    compiled: bool = False
    repaired: bool = False
    attempts: list[Attempt] = field(default_factory=list)
    traces: list[StepTrace] = field(default_factory=list)


class Kernel:
    def __init__(self, platform: Platform, io: UserIO, *, store: SkillStore | None = None,
                 policy: PolicyModel | None = None, grounder: Grounder | None = None,
                 writer: Writer | None = None, journal: Journal | None = None,
                 cancel: CancelToken | None = None, layers: Sequence[Layer] | None = None,
                 envelope: Envelope | None = None, next_step: NextStepPolicy | None = None,
                 trajectories: Trajectories | None = None) -> None:
        self.platform, self.io, self.writer = platform, io, writer
        self.store = store if store is not None else SkillStore()
        self.journal = journal or Journal()
        self.cancel = cancel or CancelToken()
        self.envelope = envelope or Envelope()
        self.interpreter = Interpreter(platform, io, self.cancel, grounder)
        if layers is None:
            layers = [SkillLayer(self.store), RuleLayer(system=hasattr(platform, "system_action"))]
            if policy:
                layers.append(ModelLayer(policy))
            if grounder:
                layers.append(VisualLayer())
        self.router = Router(layers)
        self.in_app = (InAppLoop(platform, self.interpreter, next_step, trajectories=trajectories)
                       if next_step is not None and hasattr(platform, "app_context") else None)

    def handle(self, utterance: Utterance) -> Outcome | None:
        if not utterance.final:
            return None  # partial hypotheses only pre-warm (ticket B3)
        if utterance.mode == CONTINUOUS:
            return self.command(utterance.text, continuous=True)
        if utterance.mode == DICTATION and utterance.spoken_punctuation:
            self.cancel.reset()
            return self._dictate(utterance.text, DICTATION, formatted=True)
        return {DICTATION: self.dictate, COMPOSE: self.compose}.get(utterance.mode, self.command)(utterance.text)

    # --- dictation: no router, no model ----------------------------------------------------------
    def dictate(self, text: str) -> Outcome:
        self.cancel.reset()
        return self._dictate(text, DICTATION)

    def _dictate(self, text: str, mode: str, *, formatted: bool = False) -> Outcome:
        began = time.perf_counter()
        outcome = Outcome(False, mode, layer="direct")
        if not formatted:
            text = format_dictation(text)
        focused = self.platform.snapshot().focused
        if not text or focused is None or "editable" not in focused.states:
            outcome.reason = "no_field"
            self.io.notify("Nenhum campo de texto em foco.")
        else:
            run = self.interpreter.run(Program((Step("type", text="{text}"),)), {"text": text},
                                       envelope=self.envelope)
            outcome.ok, outcome.reason, outcome.traces = run.ok, run.reason, run.traces
        return self._finish(outcome, began, text, {"text": text})

    # --- composition: a model drafts, the human approves, dictation inserts -------------------------
    def compose(self, text: str) -> Outcome:
        began = time.perf_counter()
        self.cancel.reset()  # once per request: a stop during the draft or its approval must stick
        focused = self.platform.snapshot().focused
        draft = self.writer.write(text, (focused.value if focused else None) or "") if self.writer else None
        if not draft or not self.io.confirm(f"Inserir este rascunho?\n{draft}"):
            return self._finish(Outcome(False, COMPOSE, reason="declined" if draft else "no_writer"), began, text)
        outcome = self._dictate(draft, COMPOSE)
        outcome.ms = (time.perf_counter() - began) * 1000
        return outcome

    # --- command: route -> run -> (compile | repair | escalate) --------------------------------------
    def command(self, text: str, *, continuous: bool = False) -> Outcome | None:
        began = time.perf_counter()
        self.cancel.reset()
        outcome = Outcome(False, COMMAND)
        prefix = re.match(r"^\s*flyboard(?:\s*,\s*|\s+)", text, re.IGNORECASE) if continuous else None
        if prefix:
            text = text[prefix.end():]
        confirmed_edit = bool(prefix)
        request, skip = Request(text), set()
        if continuous:
            skip.update(layer.name for layer in self.router.layers if layer.name not in {"L0", "L1", "L2"})
        use_loop = bool(self.in_app and (not continuous or prefix) and in_app_goal(text))
        proposal = None
        while True:
            graph = self.platform.snapshot()
            routed = time.perf_counter()
            decision = self.router.route(request, graph, skip | {"L2", "L2v"} if use_loop else skip)
            outcome.route_ms += (time.perf_counter() - routed) * 1000
            outcome.attempts += decision.attempts
            proposal = decision.proposal
            if use_loop and proposal and proposal.layer == "L1" and len(proposal.program.steps) == 1 \
                    and proposal.program.steps[0].op == "search" \
                    and self.platform.app_context()[1].casefold() in {"spotify.exe", "claude.exe", "discord.exe", "code.exe"}:
                proposal = None
            if proposal is None:
                if use_loop and not outcome.traces:
                    run, program, env, initial, _ = self.in_app.run(text, self.envelope)
                    if run.traces or run.reason not in {"no_verified_steps", "invalid_next_step"}:
                        outcome.ok, outcome.reason, outcome.traces = run.ok, run.reason, run.traces
                        outcome.layer = "L2-loop"
                        if run.ok:
                            self._learn(text, Proposal(program, 1.0, env=env), initial, run, outcome)
                        elif run.reason == "ask":
                            self.io.notify("Qual resultado ou controle do aplicativo você quer usar?")
                        elif run.reason != "cancelled":
                            self.io.notify("Não consegui verificar a conclusão no aplicativo.")
                        return self._finish(outcome, began, text, env)
                    use_loop = False
                    continue
                if continuous and not outcome.traces:
                    return None
                outcome.layer, outcome.reason = "", outcome.reason or "no_route"
                self.io.notify(f"Não sei fazer isso ainda: “{text}”.")
                break
            outcome.layer = proposal.layer
            if continuous and (proposal.missing or proposal.unnamed):
                return None
            if continuous and not confirmed_edit and any(
                step.op in {"set", "type", "toggle"} or (
                    step.op == "key" and render(step.text or "", proposal.env).lower() not in
                    {"tab", "shift+tab", "esc", "alt+tab", "ctrl+tab", "ctrl+shift+tab", "win+s", "win+e"}
                ) for step in proposal.program.steps
            ):
                if not self.io.confirm(f"Executar o comando ouvido e alterar conteúdo? “{text}”"):
                    outcome.reason = "declined"
                    break
                confirmed_edit = True
            if proposal.missing and not self.io.confirm(self._partial(proposal, graph)):
                outcome.reason = "incomplete"
                break
            approved = {}
            if proposal.unnamed and not proposal.missing:
                approved = self._risky(proposal, graph)
                ask = "; ".join(self._plan(proposal, graph, proposal.unnamed))
                ask = ask[0].upper() + ask[1:]
                said = text.strip().rstrip(".!?")
                # One question for both gates: what was asked, and the control it would press.
                prompt = f"{said[:1].upper()}{said[1:]}? ({ask})" if approved else f"{ask}?"
                self.interpreter._arm(False)  # the user may reach for the mouse to answer
                if not self.io.confirm(prompt):
                    outcome.reason = "declined"
                    break
            run = self.interpreter.run(proposal.program, proposal.env, envelope=self.envelope, approved=approved)
            outcome.traces += run.traces
            outcome.ok, outcome.reason = run.ok, run.reason
            if run.ok:
                self._learn(text, proposal, graph, run, outcome)
                break
            # A step that failed its post-condition has already acted: never run it a second time.
            acted = run.traces[-1].method not in ("", "none")
            if proposal.skill:
                if run.reason in REPAIRABLE and not acted and (not continuous or confirmed_edit) \
                        and self._repair(proposal, run, outcome):
                    break
                self.store.record(proposal.skill, ok=False)
            # Another layer may retry from scratch only while nothing has been changed yet.
            # A failed repair counts too: its fix or the steps after it may have acted.
            last = outcome.traces[-1]
            touched = acted or last.method not in ("", "none") or any(
                t.ok and t.risk >= Risk.EDIT for t in outcome.traces)
            if run.reason not in REPAIRABLE or touched:
                if run.reason == UNVERIFIED:
                    self.io.notify("Comando enviado, mas não consegui verificar o efeito solicitado."
                                   if last.method == "system"
                                   else "Cliquei, mas não consegui verificar o efeito solicitado.")
                elif touched:
                    self.io.notify(f"Parei no passo {run.failed + 1}: {last.source}")
                break
            skip.add(proposal.layer)
        return self._finish(outcome, began, text, proposal.env if proposal else None)

    def _partial(self, proposal: Proposal, graph) -> str:
        """Ask before running a plan that leaves out something the request names."""
        plan = self._plan(proposal, graph, range(len(proposal.program.steps)))
        return f"O plano não cobre {', '.join(proposal.missing)}. Fazer só isto: {'; '.join(plan)}?"

    def _risky(self, proposal: Proposal, graph) -> dict[int, str]:
        """The unnamed steps the executor would ask about again, with the id of the control each one shows."""
        risky = {}
        for index in proposal.unnamed:
            step = proposal.program.steps[index]
            nodes = resolve(step.selector, graph, proposal.env, step.op)
            if len(nodes) == 1 and classify_target(step.op, nodes[0], graph) > self.envelope.max_risk:
                risky[index] = nodes[0].id
        return risky

    def _plan(self, proposal: Proposal, graph, indexes) -> list[str]:
        plan = []
        for index in indexes:
            step = proposal.program.steps[index]
            sel = step.selector
            nodes = resolve(sel, graph, proposal.env, step.op) if sel and sel.kind not in ("visual", "focused") else []
            node = nodes[0] if len(nodes) == 1 else None
            plan.append(self.interpreter._prompt(step, node, proposal.env).removeprefix("Confirmar: ").rstrip("?"))
        return plan

    def _learn(self, text: str, proposal: Proposal, graph, run: RunResult, outcome: Outcome) -> None:
        if proposal.skill:
            self.store.record(proposal.skill, ok=True)
            outcome.skill = proposal.skill.name
            return
        if proposal.missing or proposal.unnamed or any(
            step.op in SYSTEM_OPS or (step.selector and step.selector.kind == "visual")
            for step in proposal.program.steps
        ):
            return
        confirmed = {t.index: t.confirmed for t in run.traces if t.confirmed}
        compiled = compile_skill(text, proposal.program, proposal.env, graph, confirmed, observations=run.observations)
        if compiled:
            skill = self.store.add(compiled[0])
            outcome.skill, outcome.compiled = skill.name, True

    def _repair(self, proposal: Proposal, run: RunResult, outcome: Outcome) -> bool:
        """Self-healing: re-derive the broken step from its intent, finish the run, patch the skill."""
        skill, index = proposal.skill, run.failed
        step = skill.steps[index]
        if not step.intent:
            return False
        graph = self.platform.snapshot()
        intent = substitute(step.intent, proposal.env).replace("{{", "{").replace("}}", "}")
        skip = {"L0", "L2v"}
        while True:
            decision = self.router.route(Request(intent), graph, skip=skip)
            outcome.attempts += decision.attempts
            if decision.proposal is None:
                return False
            if not decision.proposal.missing and not decision.proposal.unnamed:
                break
            skip.add(decision.proposal.layer)  # half a fix must not be saved: let the next layer try
        fix = decision.proposal
        # The user already approved this step if a `confirm` ran right before it.
        granted = index > 0 and skill.steps[index - 1].op == "confirm"
        patched = self.interpreter.run(fix.program, fix.env, envelope=self.envelope, granted=granted)
        outcome.traces += patched.traces
        if not patched.ok:
            outcome.reason = patched.reason
            return False
        rest = self.interpreter.run(skill.program, proposal.env, start=index + 1, envelope=self.envelope)
        outcome.traces += rest.traces
        outcome.ok, outcome.reason = rest.ok, rest.reason
        if not rest.ok:
            return False
        # Express the fix in the skill's own parameters: same value -> same parameter, else literal.
        by_value = {value: "{" + name + "}" for name, value in proposal.env.items()}
        mapping = {hole: by_value.get(value, value.replace("{", "{{").replace("}", "}}"))
                   for hole, value in fix.env.items()}
        confirmed = {t.index: t.confirmed for t in patched.traces if t.confirmed}
        steps = learned_steps(fix.program, mapping, fix.env, graph, patched.observations, confirmed)
        new = patch(skill, index, steps) if steps else None
        if new:
            self.store.add(new)
            outcome.repaired = True
        self.store.record(skill, ok=True)
        outcome.skill, outcome.layer = skill.name, f"L0+{fix.layer}"
        return True

    def _finish(self, outcome: Outcome, began: float, text: str, env=None) -> Outcome:
        outcome.ms = (time.perf_counter() - began) * 1000
        self.journal.write(outcome, text, env)
        return outcome


__all__ = ["Kernel", "Outcome", "Selector", "Writer"]
