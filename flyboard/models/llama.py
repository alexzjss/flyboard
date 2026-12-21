"""Adapters for a local, Jinja-enabled llama.cpp server."""
from __future__ import annotations

import base64
import http.client
import io
import json
import math
from dataclasses import dataclass
from urllib.parse import urlsplit

from flyboard.core.graph import UIGraph
from flyboard.core.io import UserIO
from flyboard.core.safety import CancelToken, Envelope
from flyboard.dsl import Program, holes, loads_program, rewrite
from flyboard.journal import Journal
from flyboard.kernel import Kernel
from flyboard.perception import serialize
from flyboard.platform.base import Platform
from flyboard.router import RuleLayer, VisualLayer
from flyboard.router.base import Proposal, Request
from flyboard.skills import SkillLayer, SkillStore

from .grammar import POINT_GRAMMAR, fly_grammar
from .prompts import (
    GROUND_SYSTEM,
    MAX_SLOTS,
    POLICY_SYSTEM,
    WRITER_SYSTEM,
    data,
    has_json_literal,
    policy_prompt,
    screenshot_image,
    slots_for,
)


class ModelError(RuntimeError):
    pass


@dataclass(frozen=True)
class Completion:
    text: str
    score: float | None
    complete: bool


class LlamaClient:
    def __init__(self, url: str = "http://127.0.0.1:8080", *, model: str = "holo",
                 timeout: float = 10.0) -> None:
        local = urlsplit(url)
        if (local.scheme != "http" or local.hostname not in {"127.0.0.1", "::1"}
                or local.path not in {"", "/"} or local.query or local.fragment or local.username is not None):
            raise ValueError("llama.cpp must use a numeric loopback HTTP URL")
        self.host, self.port = local.hostname, local.port or 80
        self.model, self.timeout = model, timeout

    def complete(self, system: str, user: str, *, max_tokens: int,
                 grammar: str | None = None, png: bytes | None = None) -> Completion:
        content: str | list[dict] = user
        if png is not None:
            buffer = io.BytesIO()
            screenshot_image(png).save(buffer, format="PNG")
            url = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")
            content = [{"type": "image_url", "image_url": {"url": url}}, {"type": "text", "text": user}]
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}],
            "max_tokens": max_tokens,
            "temperature": 0,
            "chat_template_kwargs": {"enable_thinking": False},
            "cache_prompt": True,
        }
        if grammar:
            body.update(grammar=grammar, logprobs=True, top_logprobs=1)
        conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        try:
            conn.request("POST", "/v1/chat/completions", json.dumps(body),
                         {"Content-Type": "application/json"})
            response = conn.getresponse()
            if response.status != 200:
                raise ModelError(f"llama.cpp returned HTTP {response.status}")
            choice = json.loads(response.read(2**20))["choices"][0]
            text = choice["message"]["content"]
            if not isinstance(text, str):
                raise ModelError("llama.cpp returned no text")
            tokens = (choice.get("logprobs") or {}).get("content") or ()
            values = [token["logprob"] for token in tokens]
            score = (math.exp(sum(values) / len(values))
                     if values and all(math.isfinite(v) and v <= 0 for v in values) else None)
            return Completion(text, score, choice["finish_reason"] == "stop")
        except (OSError, http.client.HTTPException, ValueError, TypeError, KeyError, IndexError, AttributeError) as error:
            raise ModelError("invalid or unavailable llama.cpp response") from error
        finally:
            conn.close()


@dataclass(frozen=True)
class Calibration:
    """Empirical rates in equally spaced score bins; unobserved bins abstain."""

    rates: tuple[float | None, ...] = ()

    def __post_init__(self) -> None:
        if any(rate is not None and not 0 <= rate <= 1 for rate in self.rates):
            raise ValueError("calibration rates must be in [0, 1]")

    def estimate(self, score: float | None) -> float:
        if score is None:
            return 0.0
        if not self.rates:
            return score  # uncalibrated until fitted on the calibration split
        return self.rates[min(int(score * len(self.rates)), len(self.rates) - 1)] or 0.0


def _bound(program: Program, slots: dict[str, str]) -> dict[str, str] | None:
    if not 1 <= len(program.steps) <= 4:
        return None
    used = set()

    def collect(text: str) -> str:
        used.update(holes(text))
        return text

    for step in program.steps:
        if step.op in {"confirm", "open"}:
            return None
        if step.op in {"set", "type"} and step.text not in {f"{{{name}}}" for name in slots}:
            return None
        rewrite(step, collect)
    return {name: slots[name] for name in slots.keys() & used} if used <= slots.keys() else None


class HoloPolicy:
    def __init__(self, client: LlamaClient, calibration: Calibration = Calibration()) -> None:
        self.client, self.calibration = client, calibration

    def generate(self, request: str, graph: UIGraph) -> tuple[Completion, dict[str, str]]:
        masked, slots = slots_for(request)
        if len(slots) > MAX_SLOTS:
            return Completion("-- abstain", None, True), {}
        tree = serialize(graph)
        refs = [line.split(" ", 1)[0][1:] for line in tree.split("\n") if line.startswith("@")]
        return self.client.complete(POLICY_SYSTEM, policy_prompt(masked, tree), max_tokens=192,
                                    grammar=fly_grammar(refs, slots)), slots

    def proposal(self, completion: Completion, slots: dict[str, str]) -> Proposal | None:
        if not completion.complete:
            return None
        try:
            program = loads_program(completion.text)
        except (ValueError, RecursionError):
            return None
        env = _bound(program, slots)
        if env is None:
            return None
        return Proposal(program, self.calibration.estimate(completion.score), env=env)

    def plan(self, request: str, graph: UIGraph) -> tuple[str, float] | None:
        """PolicyModel's text-only path can return only programs without bound slots."""
        try:
            completion, slots = self.generate(request, graph)
        except ModelError:
            return None
        proposal = self.proposal(completion, slots)
        if proposal and not proposal.env:
            return completion.text, proposal.confidence
        return None


class HoloLayer:
    """L2 with bound copy slots, which the text-only PolicyModel ABI cannot carry."""

    name = "L2"

    def __init__(self, policy: HoloPolicy) -> None:
        self.policy = policy

    def propose(self, request: Request, graph: UIGraph) -> Proposal | None:
        try:
            return self.policy.proposal(*self.policy.generate(request.text, graph))
        except ModelError:
            return None


class _PlainRuleLayer(RuleLayer):
    def propose(self, request: Request, graph: UIGraph) -> Proposal | None:
        if has_json_literal(request.text):
            return None
        return super().propose(request, graph)


class HoloGrounder:
    def __init__(self, client: LlamaClient, calibration: Calibration = Calibration()) -> None:
        self.client, self.calibration = client, calibration

    def generate(self, description: str, png: bytes) -> Completion:
        return self.client.complete(GROUND_SYSTEM, data(description=description),
                                    max_tokens=32, grammar=POINT_GRAMMAR, png=png)

    def point(self, completion: Completion, size: tuple[int, int]) -> tuple[int, int, float] | None:
        if not completion.complete or min(size) < 1:
            return None
        try:
            point = json.loads(completion.text)
        except ValueError:
            return None
        if not isinstance(point, dict) or point.keys() != {"x", "y"}:
            return None
        coords = point["x"], point["y"]
        if any(type(coord) is not int or not 0 <= coord <= 1000 for coord in coords):
            return None
        x, y = (min(dim - 1, coord * dim // 1000) for coord, dim in zip(coords, size))
        return x, y, self.calibration.estimate(completion.score)

    def ground(self, description: str, png: bytes, size: tuple[int, int]) -> tuple[int, int, float] | None:
        try:
            return self.point(self.generate(description, png), size)
        except (ModelError, ValueError):
            return None


class HoloWriter:
    def __init__(self, client: LlamaClient) -> None:
        self.client = client

    def write(self, request: str, context: str) -> str | None:
        try:
            completion = self.client.complete(WRITER_SYSTEM, data(request=request, context=context), max_tokens=512)
        except ModelError:
            return None
        return (completion.text.strip() or None) if completion.complete else None


def holo_kernel(platform: Platform, io: UserIO, *, client: LlamaClient | None = None,
                policy_calibration: Calibration = Calibration(), ground_calibration: Calibration = Calibration(),
                store: SkillStore | None = None, journal: Journal | None = None,
                cancel: CancelToken | None = None, envelope: Envelope | None = None) -> Kernel:
    """Assemble the standard router with copy slots using only public runtime interfaces."""
    store = store if store is not None else SkillStore()
    client = client if client is not None else LlamaClient()
    return Kernel(
        platform, io, store=store, journal=journal, cancel=cancel, envelope=envelope,
        layers=[SkillLayer(store), _PlainRuleLayer(), HoloLayer(HoloPolicy(client, policy_calibration)), VisualLayer()],
        grounder=HoloGrounder(client, ground_calibration), writer=HoloWriter(client),
    )
