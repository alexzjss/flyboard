"""Generate document-level Fly targets from the original synthetic UI generator."""
from __future__ import annotations

import argparse
import json
import os
import random
from pathlib import Path

from playwright.sync_api import sync_playwright

from datagen.generate import VIEWPORTS
from datagen.typing_tasks import typing_task
from datagen.ui import SURFACES, render
from flyboard.core.io import ScriptedIO
from flyboard.dsl import loads_program
from flyboard.executor import Interpreter
from flyboard.models.prompts import data, policy_prompt, policy_tree, slots_for
from flyboard.platform.browser import BrowserPlatform
from train.fly_l7_kaggle import PROFILES
from train.fly_l8_data import FORM_MODES, form, visual_scene
from train.fly_l10_data import L10_MODES
from train.fly_l10_data import form as l10_form

UNICODE = ('Coração “aspas” — 東京 😀', 'Cafe\u0301 {rótulo} \\x\n  São Paulo ', 'João: "Bonjour" — مرحبا')
MODES = ("direct", "literal", "submit", "trajectory", "functional", "absent", "ground", "compose")
L7_TRAIN_MODES = ("direct", "literal", "ground", "trajectory", "submit", "ground",
                  "functional", "trajectory", "literal", "ground", "absent", "compose",
                  "trajectory", "literal", "ground", "compose")
L8_TRAIN_MODES = ("multi_fill", "visual_scene", "check_click", "form_extra", "reverse_fill", "visual_scene",
                  "literal", "multi_fill", "visual_scene", "trajectory", "check_click", "ground",
                  "absent", "reverse_fill", "form_extra", "compose")
L9_TARGET_MODES = ("multi_fill", "reverse_fill", "check_click", "form_extra",
                   "multi_fill", "reverse_fill", "check_click", "form_extra",
                   "multi_fill", "reverse_fill", "check_click", "form_extra",
                   "form_extra", "visual_scene")
L9_REPLAY_END = 2560
L9_TARGET_END = L9_REPLAY_END + 1120
L9_MIX_END = L9_TARGET_END + 160
VISUAL_MODES = ("visual_board", "visual_control", "visual_control", "visual_board")
VISUAL_VIEWPORTS = (*VIEWPORTS, (960, 540), (1280, 720), (768, 1024))
L2V2_VIEWPORTS = (*VISUAL_VIEWPORTS, (480, 800), (900, 500), (1440, 900), (1280, 960),
                  (1080, 640), (800, 450), (600, 900))


def q(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)


def _literal(rng, lang: str) -> str:
    return rng.choice(UNICODE) if rng.randrange(2) else typing_task(rng, lang, False)[1]


def _l7_literal(rng, lang, *, multiline):
    fragment = rng.choice(UNICODE)
    if not multiline:
        fragment = fragment.replace("\n", " ")
    if rng.randrange(3):
        fragment += ', ' + ('revisão "final" 😀' if lang == "pt" else 'review "final" 😀')
    if rng.randrange(2):
        fragment = "; ".join(
            f"{rng.randrange(100, 10000)}: {fragment}" for _ in range(rng.randrange(3, 8)))
    return fragment


def _policy(rng, graph, mode, lang, label, function, stage, *, l7=False):
    pt = lang == "pt"

    def ref(automation_id):
        return "@" + next(node.id for node in graph if node.automation_id == automation_id)

    if mode in {"direct", "functional", "absent"}:
        request = (f"Acione o controle que {function}." if pt else f"Activate the control that {function}.")
        if mode != "functional" and not rng.randrange(2):
            request = (f"Clique em {label}." if pt else f"Click {label}.")
        program = "-- abstain" if mode == "absent" else f'invoke {ref("target")}'
        goal = {"activated": "#target"} if mode != "absent" else {}
    elif mode == "trajectory":
        project, rename, field, *_ = stage
        literal = f'{rng.choice(("Aurora", "Maple", "Órbita", "東"))} {rng.randrange(100, 10000)}'
        if l7:
            literal = _l7_literal(rng, lang, multiline=False)
        quoted = f'«{literal}»' if l7 else q(literal)
        request = (f'Abra {project}, escolha {rename}, preencha {field} com {quoted} e aplique com Control+Enter.'
                   if pt else f'Open {project}, choose {rename}, fill {field} with {quoted} and apply with Control+Enter.')
        textbox = f"textbox {q(field)}"
        menuitem = f"menuitem {q(rename)}"
        program = (f'invoke {ref("menu")} => exists {menuitem}\n'
                   f'invoke {menuitem} => focused {textbox}\n'
                   f'set {textbox} = "{{v1}}"\nkey "Control+Enter" => gone {textbox}')
        goal = {"values": {"#name": literal, "#status": literal}}
    else:
        field = "Mensagem" if pt else "Message"
        literal = _l7_literal(rng, lang, multiline=True) if l7 else _literal(rng, lang)
        method = rng.choice(("set", "type")) if mode == "literal" else "type"
        if l7 and '"' in literal and "”" in literal:
            method = "type"
        if method == "set":
            quoted = f'"{literal}"' if '"' not in literal else f'“{literal}”'
            request = f"Preencha {field} com {quoted}" if pt else f"Fill {field} with {quoted}"
            program = f'set {ref("message")} = "{{v1}}"'
        else:
            request = f"Foque {field} e digite «{literal}»" if pt else f"Focus {field} and type «{literal}»"
            program = f'focus {ref("message")}\ntype "{{v1}}"'
        goal = {"values": {"#message": literal}}
        if mode == "submit":
            request += " Depois aplique com Control+Enter." if pt else " Then apply with Control+Enter."
            program += f'\nkey "Control+Enter" => state {ref("message")} disabled'
            goal["values"]["#status"] = literal
    return policy_row(graph, request, program, goal)


def policy_row(graph, request, program, goal):
    masked, slots = slots_for(request, graph)
    tree = policy_tree(masked, graph, tuple(slots.values()))
    if tree is None:
        raise ValueError("Synthetic policy request exceeds the prompt budget")
    return {'task': "policy", 'request': request, 'prompt': policy_prompt(masked, tree),
                'target': program, 'goal': goal, 'steps': len(loads_program(program).steps)}


def goal_holds(page, goal: dict, *, values_only: bool = False) -> bool:
    for selector, value in goal.get("values", {}).items():
        if page.locator(selector).evaluate("(element) => element.value") != value:
            return False
    if not values_only and any(page.locator(selector).is_checked() != expected
                               for selector, expected in goal.get("checks", {}).items()):
        return False
    return values_only or not goal.get("activated") or (
        page.locator(goal["activated"]).get_attribute("data-activated") == "true")


def make_row(platform, rng, split, mode, lang, surface, directory, name, *, l7=False, absent=None, varied=False):
    page = platform.page
    if mode == "visual_board":
        return visual_scene(rng, lang, name, directory, platform, absent=absent, embedded=True, varied=varied)
    if mode == "visual_scene":
        return visual_scene(rng, lang, name, directory, platform)
    if mode in FORM_MODES or mode in L10_MODES:
        html, request, steps, goal = (l10_form(rng, mode, _l7_literal) if mode in L10_MODES else
                                      form(rng, mode, lang, _l7_literal))
        page.set_content(html)
        graph = platform.snapshot()
        ids = {node.automation_id: node.id for node in graph}
        program = "\n".join((f"{op} @{ids[field]}" if field else op) + (
            f" = {arg}" if op == "set" else f" {arg}" if arg else "") for op, field, arg in steps) or "-- abstain"
        row = policy_row(graph, request, program, goal)
        return verified_policy(platform, row, html, name)
    render_mode = {"submit": "literal", "ground": "direct",
                   "visual_control": "absent" if absent else "direct"}.get(mode, mode)
    html, _, _, label, function, stage = render(rng, split, lang, surface, render_mode)
    page.set_content(html)
    if mode == "compose":
        request, target, criteria = typing_task(rng, lang, True)
        return {'task': "writer", 'request': request, 'prompt': data(request=request, context=""),
                    'target': target, 'criteria': criteria}
    if mode in {"ground", "visual_control"}:
        separate = mode == "visual_control"
        if separate:
            page.locator(".shell").evaluate(
                "(el, [x,y]) => { el.style.marginLeft = x+'vw'; el.style.marginTop = y+'vh'; }",
                [rng.randrange(0, 32), rng.randrange(0, 45)])
            if varied:
                page.add_style_tag(content=".actions{flex-wrap:wrap}" + rng.choice((
                    ".actions{display:grid;grid-template-columns:repeat(2,minmax(0,1fr))}",
                    ".actions{flex-direction:column;align-items:flex-start}",
                    "button{padding:4px 8px;font-size:12px}",
                    "button{padding:12px 18px;font-size:17px}",
                )))
        if (not separate or not absent) and rng.randrange(2):
            page.locator("#target").evaluate("""(button) => {
                const canvas = document.createElement('canvas');
                const {width, height} = button.getBoundingClientRect();
                const style = getComputedStyle(button);
                canvas.id = button.id;
                canvas.width = Math.ceil(width);
                canvas.height = Math.ceil(height);
                canvas.style.verticalAlign = 'middle';
                const ctx = canvas.getContext('2d');
                ctx.strokeStyle = style.borderColor;
                ctx.strokeRect(0.5, 0.5, canvas.width - 1, canvas.height - 1);
                ctx.fillStyle = style.color;
                ctx.font = style.font;
                ctx.textAlign = 'center';
                ctx.textBaseline = 'middle';
                ctx.fillText(button.innerText.trim(), canvas.width / 2, canvas.height / 2,
                             canvas.width - 4);
                button.replaceWith(canvas);
            }""")
        box = None if separate and absent else page.locator("#target").bounding_box()
        width, height = platform.snapshot().size
        if varied and box:
            page.locator("#target").scroll_into_view_if_needed()
            box = page.locator("#target").bounding_box()
        png = Path("images") / f"{name}.png"
        (directory / png).write_bytes(platform.screenshot())
        if not separate:
            absent = rng.randrange(8 if l7 else 4) == 0
        if separate:
            description = rng.choice((label, f"controle que {function}") if lang == "pt"
                                     else (label, f"control that {function}"))
        else:
            description = (("controle Compartimento Z-999" if lang == "pt" else "Z-999 compartment control")
                           if absent else label)
        target, bbox = "null", None
        if not absent:
            x, y, w, h = (box[key] for key in ("x", "y", "width", "height"))
            if varied:
                x, y, right, bottom = max(0, x), max(0, y), min(width, x + w), min(height, y + h)
                w, h = right - x, bottom - y
            bbox = [x, y, x + w, y + h]
            target = f'{{"x":{round((x + w/2) * 1000 / width)},"y":{round((y + h/2) * 1000 / height)}}}'
        return {'task': "ground", 'request': description, 'prompt': data(description=description), 'target': target,
                'image': png.as_posix(), 'size': [width, height], 'bbox': bbox,
                **({"html": html} if separate else {})}

    row = _policy(rng, platform.snapshot(), mode, lang, label, function, stage, l7=l7)
    return verified_policy(platform, row, html, name)


def verified_policy(platform, row, html, name):
    _, slots = slots_for(row["request"], platform.snapshot())
    if row["steps"]:
        result = Interpreter(platform, ScriptedIO([True] * 4), default_within_ms=250).run(
            loads_program(row["target"]), slots)
        if not (result.ok and all(trace.verified for trace in result.traces)
                and goal_holds(platform.page, row["goal"])):
            raise RuntimeError(f"Fly oracle failed for {name}: {result.reason}, {row['target']}")
    return dict(row, html=html)


def generate(directory: Path, *, count: int, calibration_count: int, test_count: int,
             seed: int = 42, browser_path: str | None = None, curriculum: str = "standard") -> None:
    (directory / "images").mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=browser_path or os.environ.get("FLYBOARD_BROWSER"))
        for split, count_, offset in (("train", count, 0), ("calibration", calibration_count, 500_009),
                                      ("test", test_count, 1_000_003)):
            if count_ == 0:
                continue
            profile = curriculum if split == "train" or curriculum in {"l2v1", "l2v2"} else "standard"
            modes = {"l7": L7_TRAIN_MODES, "l8": L8_TRAIN_MODES,
                     "l2v1": VISUAL_MODES, "l2v2": VISUAL_MODES, "l10": L10_MODES}.get(profile, MODES)
            rng = random.Random(seed + offset)
            with (directory / f"{split}.jsonl").open("w", encoding="utf-8") as stream:
                for i in range(count_):
                    j = i
                    if profile == "l10" and i >= L9_MIX_END:
                        if i == L9_MIX_END:
                            rng = random.Random(seed + offset + i)
                        modes, j = L10_MODES, i - L9_MIX_END
                    elif profile in {"l9", "l10"}:
                        if i == L9_REPLAY_END or i == L9_TARGET_END:
                            rng = random.Random(seed + offset + i)
                        if i < L9_REPLAY_END:
                            modes = L7_TRAIN_MODES
                        elif i < L9_TARGET_END:
                            modes, j = L9_TARGET_MODES, i - L9_REPLAY_END
                        else:
                            modes, j = ("neighbor_absent",) * 2, i - L9_TARGET_END
                    visual = profile in {"l2v1", "l2v2"}
                    varied = profile == "l2v2"
                    viewports = L2V2_VIEWPORTS if varied else VISUAL_VIEWPORTS if visual else VIEWPORTS
                    width, height = rng.choice(viewports)
                    if not visual or i % 96 == 0:
                        page = browser.new_page(viewport={"width": width, "height": height})
                    else:
                        page.set_viewport_size({"width": width, "height": height})
                    name = f"{split}-{i:05}"
                    mode = modes[j % len(modes)]
                    lang = "pt" if mode in L10_MODES else ("pt", "en")[(j + j // len(modes)) % 2]
                    row = make_row(BrowserPlatform(page), rng, "train" if split == "train" else "test",
                                   mode, lang, rng.choice(list(SURFACES)), directory, name,
                                   l7=profile != "standard", absent=rng.randrange(5) == 0 if visual else None,
                                   varied=varied)
                    stream.write(json.dumps(dict(row, split=split, id=name, mode=mode, language=lang,
                                                 viewport=[width, height]), ensure_ascii=False) + "\n")
                    if not visual or i % 96 == 95 or i == count_ - 1:
                        page.close()
        browser.close()


def main():
    parser = argparse.ArgumentParser(description="Generate synthetic Fly SFT and held-out rows")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--count", type=int, help="Training rows (default: 5440 for L10, 1600 otherwise)")
    parser.add_argument("--calibration-count", type=int, default=160)
    parser.add_argument("--test-count", type=int, default=320)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--browser-path")
    parser.add_argument("--curriculum", choices=("standard", "l7", "l8", "l9", "l2v1", "l2v2", "l10"),
                        default="standard")
    args = parser.parse_args()
    if args.count is None:
        args.count = PROFILES["l10"][0] if args.curriculum == "l10" else 1600
    generate(args.output, count=args.count, calibration_count=args.calibration_count,
             test_count=args.test_count, seed=args.seed, browser_path=args.browser_path, curriculum=args.curriculum)
    print(f"Fly data: {args.count} treino, {args.calibration_count} calibração, {args.test_count} teste.")


if __name__ == "__main__":
    main()
