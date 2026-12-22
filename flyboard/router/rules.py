"""L1: PT/EN command grammar and lightweight element ranking."""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from dataclasses import replace
from difflib import SequenceMatcher

from flyboard.core.graph import Node, UIGraph, norm
from flyboard.core.system import APP_ALIASES, SITE_HOST
from flyboard.dsl import Program, Selector, Step, quote
from flyboard.router.base import Proposal, Request
from flyboard.verifier import resolve

_CLICK = r"clique|clica|clicar|aperte|aperta|pressione|toque|acione|click|press|tap|hit"
_WRITE = r"digite|digita|escreva|escreve|coloque|coloca|type|write|enter|put"
_FILL = r"preencha|preenche|preencher|fill in|fill|set"
_ON = r"marque|marca|ative|ativa|check|enable|tick"
_OFF = r"desmarque|desmarca|desative|desativa|uncheck|disable"
_SELECT = r"selecione|seleciona|escolha|select|choose"
_OPEN = r"abra|abrir|open|launch"
_OPEN_SURFACE = re.compile(r"(?:nov[ao] (?:aba|janela)|new (?:tab|window))\b")
_SCROLL = r"role|rolar|rola|scroll"
_KEY = r"aperte|pressione|tecle|use|press|hit"
_NEXT = r"pr[oó]xim[oa]|seguinte|next"
_PREVIOUS = r"anterior|previous|prev"
_VERBS = "|".join((_CLICK, _WRITE, _FILL, _OFF, _ON, _SELECT, _OPEN, _SCROLL, _KEY, _NEXT, _PREVIOUS))
_COMMAND_START = re.compile(rf"(?:{_VERBS})\b", re.IGNORECASE)
_SEARCH = re.compile(r"(?:pesquise|procure|search)(?: por| for)?\s+(.+)", re.IGNORECASE)
_APP_SEARCH = re.compile(r"(?:procure|pesquise|find|search for) (?:o |the )?(?:app|aplicativo) (.+)", re.IGNORECASE)
_SEARCH_DESTINATION = re.compile(
    r"\s+(?:(?P<search_start>no (?:menu )?Iniciar|in (?:the )?Start(?: menu)?)"
    r"|(?P<search_explorer>no Explorador(?: de Arquivos)?|in (?:File )?Explorer)"
    r"|(?P<search_browser>no navegador|na internet|in (?:the )?browser|on the web))[.!]?$", re.IGNORECASE)
_ART = r"(?:(?:em|no|na|o|a|on|the)\s+)*"
_RELATIVE = re.compile(rf"(?:(?:v[aá]|go)\s+(?:para|to)\s+{_ART})?(?P<t>{_NEXT}|{_PREVIOUS})", re.IGNORECASE)
_FIELD = r"(?:(?:o|a|the)\s+)?(?:(?:campo|field|caixa)\s+)?"


def _command_split(starter: str) -> re.Pattern:
    return re.compile(
        rf"(\s*(?:;|,?\s+e\s+depois\s+|,?\s+depois\s+|,?\s+ent[ãa]o\s+|,?\s+and\s+then\s+|,?\s+then\s+"
        rf"|,?\s+(?:e|and)\s+(?={starter}))\s*)", re.IGNORECASE)


_SPLIT = _command_split(rf"(?:{_VERBS})\b")
_POSSIBLE_SPLIT = _command_split(r"\S")
_BARE_CONJUNCTION = re.compile(r"\s*,?\s*(?:e|and)\s+", re.IGNORECASE)
_EXPLICIT_CLICK = re.compile(rf"(?:{_CLICK})\s+(?:em|no|na|on)\s+", re.IGNORECASE)
_WRITE_FIELD = re.compile(rf"(?:{_WRITE})\s+(?P<v>.+?)\s+(?:em|no|na|in|into)\s+{_FIELD}(?P<t>.+)", re.IGNORECASE)
_PATTERNS = (
    ("select", re.compile(rf"(?:{_SELECT})\s+{_ART}(?P<t>.+?)(?:\s+(?:em|no|na|in|from)\s+(?:(?:a|the|lista|list)\s+)*(?P<scope>.+))?", re.IGNORECASE)),
    ("open", re.compile(rf"(?:{_OPEN})\s+(?:(?:o|a|the|aplicativo|app)\s+)*(?P<t>.+)", re.IGNORECASE)),
    ("scroll", re.compile(rf"(?:{_SCROLL})\s+(?:(?P<first>(?:para\s+)?(?:cima|baixo|up|down))(?:\s+(?:em|no|na|in|on)\s+{_ART}(?P<container>.+))?|{_ART}(?P<t>.+?)\s+(?P<last>(?:para\s+)?(?:cima|baixo|up|down)))", re.IGNORECASE)),
    ("key", re.compile(rf"(?:{_KEY})\s+(?:(?:(?:o|the)\s+)?(?:atalho|shortcut)\s+)?(?P<t>[\w+\s-]+)", re.IGNORECASE)),
    ("key", re.compile(r"(?P<t>(?:ctrl|control|controle|alt|shift|win|meta|cmd)\s*\+.+)", re.IGNORECASE)),
    ("relative", _RELATIVE),
    ("off", re.compile(rf"(?:{_OFF})\s+{_ART}(?P<t>.+)", re.IGNORECASE)),
    ("on", re.compile(rf"(?:{_ON})\s+{_ART}(?P<t>.+)", re.IGNORECASE)),
    ("click", re.compile(rf"(?:{_CLICK})\s+{_ART}(?:(?:bot[aã]o|button|link)\s+)?(?P<t>.+)", re.IGNORECASE)),
    ("write", _WRITE_FIELD),
    ("fill", re.compile(rf"(?:{_FILL})\s+(?P<pairs>.+)", re.IGNORECASE)),
    ("type", re.compile(rf"(?:{_WRITE})\s+(?P<v>.+)", re.IGNORECASE)),
)
_PAIR = re.compile(rf"{_FIELD}(?P<t>.+?)\s+(?:com|with|to|como)\s+(?P<v>.+)", re.IGNORECASE)
_PAIR_SPLIT = re.compile(r"(\s*,\s*(?:e\s+|and\s+)?|\s+(?:e|and)\s+)", re.IGNORECASE)
_QUOTED = re.compile(r'"([^"]*)"|“([^”]*)”|\'([^\']*)\'')
_QUOTED_SLOT = re.compile(r"\x00(\d+)\x00")
_NEED = {"click": "invoke", "write": "set_value", "fill": "set_value", "on": "toggle", "off": "toggle"}
_MODIFIERS = {"control": "ctrl", "controle": "ctrl", "ctrl": "ctrl", "shift": "shift",
              "alt": "alt", "win": "win", "meta": "win", "cmd": "win"}
_KEY_NAMES = {"retorno": "enter", "return": "enter", "escape": "esc", "espaço": "space",
              "seta para cima": "up", "seta para baixo": "down",
              "seta para esquerda": "left", "seta para direita": "right"}
_SINGLE_KEYS = set("enter esc tab space up down left right home end pageup pagedown backspace delete".split())
_OPTION_ROLES = frozenset({"listitem", "menuitem", "radio", "tab"})


def is_relative_navigation(text: str) -> bool:
    return _RELATIVE.fullmatch(text.strip().rstrip(".!")) is not None


def _shortcut(text: str) -> str | None:
    *mods, key = [_KEY_NAMES.get(part, part) for part in re.split(r"\s*\+\s*", norm(text))]
    if any(mod not in _MODIFIERS for mod in mods):
        return None
    canonical = [_MODIFIERS[mod] for mod in mods]
    if len(set(canonical)) != len(canonical):
        return None
    if key in _SINGLE_KEYS or re.fullmatch(r"f(?:[1-9]|1[0-2])", key) or (mods and re.fullmatch(r"[a-z0-9]", key)):
        return "+".join((*canonical, key))
    return None


def element_query(command: str) -> str | None:
    text = command.strip().rstrip(".!")
    for kind, pattern in _PATTERNS:
        if kind in _NEED or kind == "select":
            match = pattern.fullmatch(text)
            if match and "t" in match.groupdict():
                query = match["t"].strip()
                quoted = _QUOTED.fullmatch(query)
                return next(g for g in quoted.groups() if g is not None) if quoted else query
    return None


def _system_step(clause: str, *, explorer: bool = False, restore: Callable[[str], str] = str) -> Step | None:
    text = restore(clause)
    folded = _fold(text.rstrip(".!"))
    if match := _APP_SEARCH.fullmatch(text):
        query = match[1].strip()
        if 0 < len(query) <= 160 and query.isprintable():
            return Step("app_search", text=quote(query), intent=quote(text))
    if match := re.fullmatch(r"(?:abra|open) (?:o |the )?(?:site|website) (.+)", text, re.IGNORECASE):
        host = match[1].strip().rstrip(".!")
        if len(host) <= 253 and SITE_HOST.fullmatch(host):
            return Step("open_site", text=quote(host), intent=quote(text))
        return None
    for pattern, op in (
        (r"(?:mude para|v[aá] para|switch to|go to) (?:a |o |the )?(?:aba|tab) (.+)", "switch_tab"),
        (r"(?:feche|close) (?:a |the )?(?:aba|tab) (.+)", "close_tab"),
        (r"(?:mude para|v[aá] para|switch to|go to) (?:a |the )?(?:janela|window) (.+)", "switch_window"),
        (r"(?:feche|close) (?:a |the )?(?:janela|window) (.+)", "close_window"),
    ):
        if match := re.fullmatch(pattern, text, re.IGNORECASE):
            target = match[1].strip()
            if 0 < len(target) <= 160 and target.isprintable():
                return Step(op, text=quote(target), intent=quote(text))
    for pattern, direction in (
        (r"(?:proxima aba|aba seguinte|next tab)", "next"),
        (r"(?:anterior aba|aba anterior|previous tab)", "previous"),
    ):
        if re.fullmatch(pattern, folded):
            return Step("cycle_tab", text=direction, intent=quote(text))
    if match := re.fullmatch(
            r"(?:abra|open) (?:as |the )?(?:configuracoes|settings)(?:(?: de| do| for)?) (.+)", folded):
        pages = {"wi-fi": "wifi", "wifi": "wifi", "modo aviao": "airplane", "airplane mode": "airplane",
                 "som": "sound", "sound": "sound", "tela": "display", "display": "display",
                 "bluetooth": "bluetooth"}
        if page := pages.get(match[1]):
            return Step("settings", text=page, intent=quote(text))
    for pattern, state in (
        (r"(?:ligue|ative|enable|turn on) (?:o |the )?(wi-?fi|modo aviao|airplane mode)", "on"),
        (r"(?:desligue|desative|disable|turn off) (?:o |the )?(wi-?fi|modo aviao|airplane mode)", "off"),
    ):
        if match := re.fullmatch(pattern, folded):
            return Step("wifi" if match[1].startswith("wi") else "airplane", text=state, intent=quote(text))
    if match := re.fullmatch(r'(?:conecte(?:-se)? (?:à|a) (?:rede )?|connect to (?:network )?)(.+)',
                             text, re.IGNORECASE):
        profile = match[1].strip()
        if 0 < len(profile) <= 128 and profile.isprintable() and '"' not in profile:
            return Step("wifi_connect", text=quote(profile), intent=quote(text))
    if match := re.fullmatch(r"(?:abra|abre|abrir|open|launch|foque|focus|va para|switch to) (?:o |a |the )?(.+)", folded):
        label = match[1].strip('"\'')
        if app := next((app for app, names in APP_ALIASES.items() if any(_fold(name) == label for name in names)), None):
            mode = "open_app" if folded.split()[0] in {"abra", "abre", "abrir", "open", "launch"} else "focus_app"
            return Step(mode, text=app, intent=quote(text))
    if match := _SEARCH.fullmatch(clause):
        destination = _SEARCH_DESTINATION.search(match[1])
        query = restore(match[1][:destination.start()] if destination else match[1]).strip()
        if 0 < len(query) <= 160 and query.isprintable():
            return Step(destination.lastgroup if destination else "search_explorer" if explorer else "search",
                        text=quote(query), intent=quote(text))
    if match := re.fullmatch(
            r"(?:(?:ajuste|defina|coloque|abaixe|baixe|set) (?:o |the )?)?"
            r"volume (?:para |em |to )?([0-9]{1,3})\s*%?", folded):
        if int(match[1]) <= 100:
            return Step("volume", text=match[1], intent=quote(text))
        return None
    for pattern, op, value in (
        (r"mudo|silencie(?: o (?:som|volume))?|mute(?: (?:the )?(?:sound|volume))?", "volume", "mute"),
        (r"reative (?:o )?(?:som|volume)|unmute(?: (?:the )?(?:sound|volume))?", "volume", "unmute"),
        (r"play\s*/\s*pause|(?:alternar|alterne|toggle) (?:a )?(?:reproducao|playback)", "media", "play_pause"),
        (r"(?:pause|pausar) (?:a |the )?(?:musica|reproducao|music|playback)", "media", "pause"),
        (r"(?:retome|play|resume) (?:a |the )?(?:musica|reproducao|music|playback)", "media", "play"),
        (r"(?:pule para a )?proxima (?:faixa|musica)|next (?:track|song)", "media", "next"),
        (r"(?:volte para a )?(?:faixa|musica) anterior|previous (?:track|song)", "media", "previous"),
    ):
        if re.fullmatch(pattern, folded):
            return Step(op, text=value, intent=quote(text))
    return None


def _fold(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", norm(text)) if not unicodedata.combining(c))


def _label_words(text: str) -> tuple[str, ...]:
    return tuple(word for word in re.findall(r"\w+", text) if word not in {"e", "and"})


def similarity(query: str, name: str) -> float:
    if not name:
        return 0.0
    if norm(query) == norm(name):
        return 1.0
    q, n = _fold(query), _fold(name)
    if q == n:
        return 0.95
    # From the start of a word: "Sobrenome" must not pick the field "Nome"; "ZIP" still reaches "ZipCode".
    short, long = sorted((q, n), key=len)
    if len(q) >= 3 and re.search(rf"(?<!\w){re.escape(short)}", long):
        return 0.8
    return 0.8 * SequenceMatcher(None, q, n).ratio()


def selector_for(node: Node, graph: UIGraph) -> Selector:
    """Semantic selector that denotes exactly `node` now and survives a restart."""
    twins = [other for other in graph if other.role == node.role and norm(other.name) == norm(node.name)]
    name = quote(node.name) if node.name and "*" not in node.name else None
    unique = len(twins) == 1 and name is not None
    return Selector(role=node.role, name=name, automation_id="" if unique else node.automation_id)


def _unique_selector(node: Node, graph: UIGraph, op: str = "", *, within: Selector | None = None) -> Selector | None:
    selector = replace(selector_for(node, graph), within=within)
    if resolve(selector, graph, {}, op) == [node]:
        return selector
    if within is not None:
        return None
    for parent in graph.ancestors(node):
        scope = selector_for(parent, graph)
        if scope.name is None and not scope.automation_id:
            continue
        scoped = replace(selector, within=scope)
        if resolve(scoped, graph, {}, op) == [node]:
            return scoped
    return None


class RuleLayer:
    name = "L1"

    def __init__(self, min_score: float = 0.6, margin: float = 0.05, *, ranker=None, system: bool = False) -> None:
        from flyboard.router.ranker import ElementRanker

        self.min_score, self.margin = min_score, margin
        self.ranker = ranker if ranker is not None else ElementRanker()
        self.system = system

    def propose(self, request: Request, graph: UIGraph) -> Proposal | None:
        quoted: list[str] = []

        def protect(match: re.Match) -> str:
            quoted.append(next(group for group in match.groups() if group is not None))
            return f"\x00{len(quoted) - 1}\x00"

        text = _QUOTED.sub(protect, request.text.strip())
        if '"' in text or "" in quoted:  # `""x""`, a stray quote, an empty value: no one literal to copy
            return None
        steps: list[Step] = []
        env: dict[str, str] = {}
        confidence = 1.0

        def restore(fragment: str) -> str:
            return _QUOTED_SLOT.sub(lambda m: quoted[int(m[1])], fragment)

        def value(fragment: str) -> str:
            key = f"v{len(env) + 1}"
            env[key] = restore(fragment.strip())
            return "{" + key + "}"

        def ranked_target(query: str, need: str, eligible: Callable[[Node], bool]) -> tuple[Node, float, bool] | None:
            query = restore(query.strip())
            candidates = []
            unavailable = set()
            for node in graph:
                if (not need or need in node.actions) and eligible(node):
                    if {"disabled", "offscreen"} & node.states:
                        unavailable.add(norm(node.name))
                    else:
                        candidates.append(node)
            ranked = self.ranker.rank(query, candidates, self.min_score)
            if unavailable and norm(query) in unavailable and (not ranked or ranked[0][1] < 1.0):
                return None
            unpunctuated = query.rstrip(".!")
            if unpunctuated != query and (not ranked or ranked[0][1] < 1.0):
                alternate = self.ranker.rank(unpunctuated, candidates, self.min_score)
                if unavailable and norm(unpunctuated) in unavailable and (not alternate or alternate[0][1] < 1.0):
                    return None
                ranked = alternate or ranked
            if not ranked:
                return None
            score, best, node = ranked[0]
            tied = len(ranked) > 1 and ranked[1][0] >= score - self.margin
            return node, best, tied

        def target(query: str, need: str, op: str,
                   eligible: Callable[[Node], bool] = lambda _: True, *, within: Selector | None = None) -> Selector | None:
            nonlocal confidence
            match = ranked_target(query, need, eligible)
            if match is None:
                return None
            node, best, tied = match
            confidence = min(confidence, 0.4 if tied else best)
            return _unique_selector(node, graph, op, within=within)

        def fill_target(query: str) -> tuple[Node, Selector, float] | None:
            match = ranked_target(query, _NEED["fill"], lambda _: True)
            if match is None:
                return None
            node, score, tied = match
            if _PAIR_SPLIT.search(query):
                # Fuzzy suffixes alone are not evidence that a longer fragment is a field label.
                if f" {_fold(restore(query))} " not in f" {_fold(node.name)} ":
                    return None
            if not tied and (selector := _unique_selector(node, graph, "set")) is not None:
                return node, selector, score
            return None

        def with_hole(fragment: str, hole: str) -> str:
            """Intent template: the request fragment with the copied value replaced by its hole."""
            literal = quote(env[hole.strip("{}")])
            return quote(restore(fragment)).replace(literal, hole, 1)

        clauses = (_POSSIBLE_SPLIT if self.system else _SPLIT).split(text)
        if self.system:
            parts, clauses = clauses, clauses[:1]
            for separator, right in zip(parts[1::2], parts[2::2]):
                left = clauses[-1]
                if _BARE_CONJUNCTION.fullmatch(separator):
                    system_right = _system_step(right, restore=restore)
                    literal_type = re.fullmatch(rf"(?:{_WRITE})\s+(.+)", left, re.IGNORECASE)
                    if (_SEARCH.fullmatch(left)
                            or (not _COMMAND_START.match(right) and not system_right)
                            or (system_right and literal_type and not _WRITE_FIELD.fullmatch(left)
                                and not _QUOTED_SLOT.fullmatch(literal_type[1]))):
                        clauses[-1] += separator + right
                        continue
                clauses.extend((separator, right))
            system_clauses = [part for clause in clauses[::2] for part in re.split(r"\s*,\s*", clause)]
            if len(system_clauses) > len(clauses[::2]) and all(
                _system_step(part, restore=restore) for part in system_clauses
            ):
                clauses = _SPLIT.split(";".join(system_clauses))
        explorer = False
        for index in range(0, len(clauses), 2):
            clause = clauses[index]
            if not clause:
                continue
            if self.system:
                if system := _system_step(clause, explorer=explorer, restore=restore):
                    steps.append(system)
                    if system.op == "search_explorer":
                        explorer = True
                    elif system.op in {"open_app", "focus_app"}:
                        explorer = system.text == "explorer"
                    elif system.op in {"search_start", "search_browser", "settings", "airplane", "open_site",
                                       "app_search", "switch_window"}:
                        explorer = False
                    continue
            explorer = False
            ambiguous_boundary = (index + 2 < len(clauses) and _BARE_CONJUNCTION.fullmatch(clauses[index + 1])
                                  and not _EXPLICIT_CLICK.match(clauses[index + 2]))
            plain = clause.rstrip(".!")
            kind, match = next(((k, m) for k, p in _PATTERNS
                                if (m := p.fullmatch(clause) or
                                    (plain != clause and k in {"key", "relative", "scroll"} and p.fullmatch(plain)))),
                               (None, None))
            if kind is None:
                return None
            intent = quote(restore(clause))
            if kind == "key":
                if chord := _shortcut(match["t"].rstrip(".!")):
                    steps.append(Step("key", text=chord, intent=intent))
                    continue
                if re.search(r"\b(?:atalho|shortcut)\b|\+", clause, re.IGNORECASE):
                    return None
                click = next(pattern for key, pattern in _PATTERNS if key == "click")
                kind, match = "click", click.fullmatch(clause)
                if match is None:
                    return None
            if kind == "open":
                app = restore(match["t"]).strip()
                if not match["t"].startswith("\x00"):
                    app = re.sub(r"\s+app$", "", app, flags=re.I)
                    if _OPEN_SURFACE.match(_fold(app)):
                        return None
                if not re.fullmatch(r"[^\W\d_][\w .-]{0,79}", app) or len(app.split()) > 5:
                    return None
                steps.append(Step("open", text=quote(app), intent=intent))
                continue
            if kind == "scroll":
                direction = norm(match["first"] or match["last"]).split()[-1]
                query = match["container"] or match["t"]
                if query:
                    selector = target(query, "scroll", "scroll")
                else:
                    containers = [n for n in graph if "scroll" in n.actions and not {"disabled", "offscreen"} & n.states]
                    roots = [n for n in graph if n.role == "window"]
                    focused = graph.focused
                    active = next((n for n in (focused, *graph.ancestors(focused)) if n in containers), None) if focused else None
                    node = active or (containers[0] if len(containers) == 1 else
                                      roots[0] if not containers and len(roots) == 1 else None)
                    selector = _unique_selector(node, graph, "scroll") if node else None
                if selector is None:
                    return None
                steps.append(Step("scroll", selector, arg="down" if direction in {"baixo", "down"} else "up", intent=intent))
                continue
            if kind == "relative":
                forward = bool(re.fullmatch(_NEXT, match["t"], re.IGNORECASE))
                aliases = _NEXT if forward else _PREVIOUS
                candidates = [n for n in graph if "invoke" in n.actions and not {"disabled", "offscreen"} & n.states
                              and re.fullmatch(aliases, norm(n.name))]
                if not candidates:
                    steps.append(Step("key", text="tab" if forward else "shift+tab", intent=intent))
                elif len(candidates) == 1 and (selector := _unique_selector(candidates[0], graph, "invoke")):
                    steps.append(Step("invoke", selector, intent=intent))
                else:
                    return None
                continue
            if kind == "select":
                scope, container = None, None
                if match["scope"]:
                    scope = target(match["scope"], "", "", lambda n: n.role in {"list", "combobox", "menu", "group"})
                    if scope is None:
                        return None
                    container, = resolve(scope, graph, {})
                selector = target(match["t"], "invoke", "invoke", lambda n: n.role in _OPTION_ROLES
                                  and (container is None or container in graph.ancestors(n)), within=scope)
                if selector is None:
                    return None
                steps.append(Step("invoke", selector, intent=intent))
                continue
            if kind == "type":
                if ambiguous_boundary and not _QUOTED_SLOT.fullmatch(match["v"].strip()):
                    return None
                hole = value(match["v"])
                steps.append(Step("type", text=hole, intent=with_hole(clause, hole)))
                continue
            if kind == "fill":
                labels = {_fold(node.name) for node in graph if "set_value" in node.actions and node.name}
                pairs = self._pairs(match["pairs"], fill_target, labels)
                if not pairs or (ambiguous_boundary and not _QUOTED_SLOT.fullmatch(pairs[-1][1].strip())):
                    return None
                for query, raw, selector, score in pairs:
                    hole = value(raw)
                    confidence = min(confidence, score)
                    intent = f"preencha {quote(restore(query.strip()))} com {hole}"
                    steps.append(Step("set", selector, text=hole, intent=intent))
                continue
            op = {"click": "invoke", "on": "toggle", "off": "toggle"}.get(kind, "set")
            selector = target(match["t"], _NEED[kind], op)
            if selector is None:
                return None
            if kind == "click":
                steps.append(Step("invoke", selector, intent=intent))
            elif kind in {"on", "off"}:
                steps.append(Step("toggle", selector, arg=kind, intent=intent))
            else:
                hole = value(match["v"])
                steps.append(Step("set", selector, text=hole, intent=with_hole(clause, hole)))
        if not steps:
            return None
        return Proposal(Program(tuple(steps)), confidence, env=env)

    @staticmethod
    def _pairs(text: str, target: Callable[[str], tuple[Node, Selector, float] | None],
               labels: set[str]) -> list[tuple[str, str, Selector, float]]:
        first = _PAIR.fullmatch(text)
        if first is None or (current := target(first["t"])) is None:
            return []

        pairs = []
        label = first["t"]
        seen = {current[0].id}
        label_words = [_label_words(name) for name in labels]
        parts = _PAIR_SPLIT.split(first["v"])
        value_start = 0
        for end in range(2, len(parts), 2):
            if not _PAIR.fullmatch(parts[end]):
                continue
            choice = None
            for begin in range(value_start + 2, end + 1, 2):
                raw = "".join(parts[value_start:begin - 1])
                # An explicitly quoted value cannot absorb a subsequent fragment.
                if not raw.strip() or (begin > value_start + 2
                                      and _QUOTED_SLOT.fullmatch(parts[value_start].strip())):
                    continue
                match = _PAIR.fullmatch("".join(parts[begin:end + 1]))
                if match is None or (candidate := target(match["t"])) is None:
                    continue
                if choice is not None:
                    _, whole, resolved = choice
                    # A suffix that only re-ranks the same exact compound is not a second field label.
                    if candidate[0].id == resolved[0].id and _fold(whole["t"]) == _fold(resolved[0].name):
                        continue
                    return []
                if any(_fold("".join(parts[start:stop + 1])) in labels
                       for start in range(value_start + 2, begin, 2) for stop in range(start, begin, 2)):
                    return []
                # Do not keep a word in the value if it could complete the next field label.
                tail = _label_words(_fold(raw))
                query = _label_words(_fold(match["t"]))
                if tail and query and any(words[i - 1] == tail[-1] and words[i:i + len(query)] == query
                                          for words in label_words for i in range(1, len(words))):
                    return []
                choice = raw, match, candidate
            if choice is None:
                return []
            raw, match, candidate = choice
            if candidate[0].id in seen:
                return []
            seen.add(candidate[0].id)
            pairs.append((label, raw, current[1], current[2]))
            label = match["t"]
            current = candidate
            parts[end] = match["v"]
            value_start = end
        pairs.append((label, "".join(parts[value_start:]), current[1], current[2]))
        return pairs
