"""Generate next-step supervision from synthetic desktop UIA snapshots."""
from __future__ import annotations

import argparse
import json
import random
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from flyboard.core.graph import Node, UIGraph
from flyboard.dsl import Program, Selector, Step, dumps_program
from flyboard.router.next_step import AppContext, next_step_prompt

DEFAULT_COUNTS = {"train": 720, "val": 60, "test": 120}  # episodes, not rows
TEST_SEED = 1797912174


@dataclass(frozen=True)
class App:
    title: str
    process: str
    field: tuple[str, str]
    role: str
    prompt: tuple[str, str]
    open_prompt: tuple[str, str]
    chrome: tuple[str, str]


SPOTIFY = App("Spotify", "spotify.exe", ("What do you want to play?", "O que você quer ouvir?"), "listitem",
              ('Play the track "{}" on Spotify', 'Toque a faixa "{}" no Spotify'),
              ('Open the album "{}"', 'Abra o álbum "{}"'), ("Your Library", "Now Playing View"))
EXPLORER = App("File Explorer", "explorer.exe", ("Search this PC", "Pesquisar neste computador"), "listitem",
               ('Find and open the folder "{}"', 'Procure e abra a pasta "{}"'),
               ('Open the folder "{}"', 'Entre na pasta "{}"'), ("Quick access", "This PC"))
ZEN = App("Zen Browser", "zen.exe", ("Search or enter address", "Pesquisar ou digitar endereço"), "tab",
          ('Open the site "{}" in a new tab', 'Abra o site "{}" em uma nova aba'),
          ('Switch to the "{}" tab', 'Mude para a aba "{}"'), ("New tab", "Downloads"))
FIREFOX = App("Mozilla Firefox", "firefox.exe", ZEN.field, ZEN.role, ZEN.prompt, ZEN.open_prompt,
              ("List all tabs", "Show bookmarks"))
CLAUDE = App("Claude", "claude.exe", ("Search chats", "Pesquisar conversas"), "link",
             ('Find and open the chat "{}"', 'Procure e abra a conversa "{}"'),
             ('Open the chat "{}"', 'Abra a conversa "{}"'), ("New chat", "Projects"))
SETTINGS = App("Settings", "systemsettings.exe", ("Find a setting", "Localizar uma configuração"), "listitem",
               ('Search for and open the setting "{}"', 'Pesquise e abra a configuração "{}"'),
               ('Open the setting "{}"', 'Vá até a configuração "{}"'), ("Home", "Back"))
APPS = (SPOTIFY, EXPLORER, ZEN, CLAUDE, SETTINGS)
VALUES = {
    "train": (("Aurora", "Inventário", "Samba", "Oficina", "Café", "Orchid", "Blueprint", "Résumé"),
              ("das Águas", "da Manhã", "do Sul", "Limão", "東京", "Studio", "Notes", "D'Ávila")),
    "val": (("Quasar", "Escala", "Fandango", "Sabiá"), ("da Lua", "Archive", "No. 2", "Revisão")),
    "test": (("Neblina", "Caderno", "Coração", "Acústico", "Lavender", "Glacier", "Citrus", "Eclipse"),
             ("de Vidro", "da Noite", "Workshop", "İstanbul", "中文", "— final", "Nº 3", "✨")),
}
SETTING_NAMES = {
    "train": ("Bluetooth", "Printers & scanners", "Wi-Fi", "Som", "Aplicativos padrão", "Rede e Internet",
              "Personalização", "Temas", "Armazenamento", "Atualizações"),
    "val": ("Date & time", "Tela de bloqueio", "Mouse", "Contas"),
    "test": ("Night light", "Battery saver", "Windows Update", "Acessibilidade", "Área de transferência",
             "Cores", "Teclado", "Histórico de atividades", "Tela inicial", "Dispositivos móveis"),
}


class Episode:
    def __init__(self, rng, app, request, split, episode, workflow):
        self.rng, self.app, self.request = rng, app, request
        self.split, self.id, self.workflow = split, episode, workflow
        self.ids = {}
        self.completed = []
        self.rows = []

    def node(self, key, role, name, *actions, states=()):
        if key not in self.ids:
            self.ids[key] = f"2a_{self.rng.randrange(1 << 32):x}_{self.rng.randrange(1 << 24):x}"
        return Node(self.ids[key], role, name, actions=frozenset(actions), states=frozenset(states))

    def emit(self, nodes, *, op, target=None, text=None, focused=None, title=None,
             previous_goal="", previous_result=""):
        controls = [*nodes, *(self.node(f"nav{i}", "button", name, "invoke", "focus")
                              for i, name in enumerate(self.app.chrome))]
        self.rng.shuffle(controls)
        graph = UIGraph({node.id: node for node in controls}, focus_id=focused.id if focused else "")
        context = AppContext.capture(self.app.process, title or self.app.title, graph,
                                     previous_goal, previous_result, self.completed)
        step = None if op in {"ask", "done"} else Step(
            op, Selector("ref", ref=target.id) if target else None, text)
        self.rows.append(example(self.split, self.id, len(self.rows), self.workflow,
                                 self.request, context, dumps_program(Program((step,))) if step else op))
        if step:
            self.completed.append(op + (f" @{target.id}" if target else ""))


def example(split, episode, turn, workflow, request, context, target, source="synthetic"):
    return {"split": split, "task": "next_step", "episode": episode, "turn": turn, "source": source,
            "workflow": workflow, "prompt": next_step_prompt(request, context), "target": target}


def selected(node):
    return Node(node.id, node.role, node.name, actions=node.actions, states=node.states | {"selected"})


def make_episode(rng, app, split, index, variation):
    lang = rng.randrange(2)
    first, last = VALUES[split]
    name = f"{rng.choice(first)}{rng.choice((' ', ' ', '  ', ' - '))}{rng.choice(last)}"
    if app == SETTINGS:
        name = rng.choice(SETTING_NAMES[split])
    browser = app in (ZEN, FIREFOX)
    direct = variation % 3 == 1 or (browser and variation % 3 == 2)
    playback = app == SPOTIFY and (not direct or variation % 2 == 0)
    missing = rng.randrange(4) == 0 and (direct or not browser)
    followup = playback and direct
    if browser and not direct:
        name = f"{rng.choice(first).lower()}-{index}.{('example', 'test', 'invalid')[list(VALUES).index(split)]}"
    nested = app == EXPLORER and direct and variation % 2 == 0
    parent = ("Archives", "Documentos")[lang]
    requested = f"{parent}/{name}" if nested else name
    if direct:
        template = app.open_prompt[lang]
    else:
        template = app.prompt[lang]
    if index % 4 == 3 and not followup:
        template = template.replace('"{}"', '{}')
    request = ("Play that one", "Dá play nela")[lang] if followup else template.format(requested)
    workflow = ("followup" if followup else "nested_folder" if nested else "visible" if direct
                else "new_tab" if browser else "search")
    mode = ("focused", "set") if split == "train" else (
        ("set", "focused", "focus_type") if split == "val" else ("set", "focus_type", "focused", "focus_type"))
    mode = rng.choice(mode)
    ep = Episode(rng, app, request, split, f"{split}-{index:05}", workflow if direct else f"{workflow}:{mode}")
    field = ep.node("field", "textbox", app.field[lang], "focus",
                    *(("set_value",) if mode == "set" else ()), states=("editable",))
    focus_field = ep.node("field", "textbox", field.name, *field.actions, states=("focused", "editable"))
    distractors = [ep.node(f"other{i}", app.role, label, "focus", "invoke")
                   for i, label in enumerate((f"{name} 2", f"{rng.choice(first)} {rng.choice(last)} (old)"))]
    target = ep.node("result", app.role if not playback else "listitem", name, "invoke", "focus")

    if browser and not direct:
        ep.emit(distractors, op="key", text="ctrl+t")
        if mode == "focus_type":
            ep.emit([field, *distractors], op="key", text="ctrl+l")
        ep.emit([focus_field, *distractors], op="type", text=name, focused=focus_field)
        match = ep.node("suggestion", "option", name, "invoke", states=("selected",))
        ep.emit([focus_field, match, *distractors], op="key", text="enter", focused=focus_field)
        ep.emit([field, selected(target), *distractors], op="done", title=f"{name} — {app.title}")
        return ep.rows

    if nested:
        folder = ep.node("parent", "listitem", parent, "invoke", "focus")
        ep.emit([field, folder, *distractors], op="invoke", target=folder)

    if not direct:
        if missing and variation % 4 == 3:
            ep.emit(distractors, op="ask")
            return ep.rows
        if mode == "set":
            ep.emit([field, *distractors], op="set", target=field, text=name)
        else:
            if mode == "focus_type":
                ep.emit([field, *distractors], op="focus", target=field)
            ep.emit([focus_field, *distractors], op="type", text=name, focused=focus_field)
        if app == EXPLORER or (app == SETTINGS and mode == "focus_type"):
            ep.emit([focus_field, *distractors], op="key", text="enter", focused=focus_field)

    history = {"previous_goal": app.prompt[lang].format(name), "previous_result": name} if followup else {}
    controls = [field, *distractors]
    parent_title = f"{parent} — {app.title}" if nested else None
    if missing:
        hidden = ep.node("result", target.role, name, *target.actions,
                         states=("disabled" if index % 2 else "offscreen",))
        ep.emit([*controls, hidden], op="ask", title=parent_title, **history)
        return ep.rows

    ep.emit([*controls, target], op="invoke", target=target, title=parent_title, **history)
    controls = [*controls, selected(target)]
    title = f"{name} — {app.title}"
    if playback:
        play = ep.node("play", "button", ("Play", "Reproduzir")[lang], "invoke", "focus")
        ep.emit([*controls, play], op="invoke", target=play, title=title, **history)
        controls.append(ep.node("play", "button", ("Pause", "Pausar")[lang], "invoke", "focus"))
    ep.emit(controls, op="done", title=title, **history)
    return ep.rows


def generate(split, episodes):
    rng = random.Random(TEST_SEED + tuple(DEFAULT_COUNTS).index(split))
    apps = (*APPS, FIREFOX) if split == "test" else APPS
    for index in range(episodes):
        yield from make_episode(rng, apps[index % len(apps)], split, index, index // len(apps))


def write_rows(path, rows):
    counts = Counter()
    with path.open("w", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
            counts["rows"] += 1
            counts["episodes"] += row["turn"] == 0
            counts[row["source"]] += 1
            counts[row["target"] if row["target"] in {"ask", "done"} else "step"] += 1
    return dict(counts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    for split, count in DEFAULT_COUNTS.items():
        parser.add_argument(f"--{split}-episodes", type=int, default=count)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    print(json.dumps({split: write_rows(args.output / f"{split}.jsonl", generate(
        split, getattr(args, f"{split}_episodes"))) for split in DEFAULT_COUNTS}, indent=2))


if __name__ == "__main__":
    main()
