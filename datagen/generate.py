import argparse
import json
import random
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from datagen.reward import binary_reward
from datagen.tree import Node, normalize_box, serialize
from datagen.typing_tasks import typing_task
from datagen.ui import READ_DOM, SURFACES, render

VIEWPORTS = ((640, 480), (800, 600), (1024, 768))


def snapshot(page, public_ids):
    viewport = page.viewport_size
    return [Node(**{**node, "id": public_ids[node["id"]], "parent": public_ids.get(node["parent"]),
                    "bbox": normalize_box(node["bbox"], viewport["width"], viewport["height"])})
            for node in page.evaluate(READ_DOM)]


def by_id(page, name):
    return page.locator(f"#{name}")


def box(nodes, name):
    return next(node.bbox for node in nodes if node.id == name)


def center(bbox):
    return {"x": (bbox[0] + bbox[2]) // 2, "y": (bbox[1] + bbox[3]) // 2}


def perform(page, action):
    viewport = page.viewport_size

    def pixels(x, y):
        return x * viewport["width"] / 1000, y * viewport["height"] / 1000

    kind = action["action"]
    if kind == "type":
        page.keyboard.insert_text(action["text"])
    elif kind == "hotkey":
        page.keyboard.press(action["keys"])
    elif kind in {"click", "scroll", "drag"}:
        start = pixels(action["x"], action["y"])
        if kind == "click":
            page.mouse.click(*start)
        elif kind == "scroll":
            page.mouse.move(*start)
            page.mouse.wheel(0, 240 if action["direction"] == "down" else -240)
        else:
            page.mouse.move(*start)
            page.mouse.down()
            page.mouse.move(*pixels(action["end_x"], action["end_y"]), steps=12)
            page.mouse.up()


def trajectory_steps(page, name):
    return (
        ("click", "menu", None, {}, lambda: expect(by_id(page, "rename")).to_be_visible()),
        ("click", "rename", None, {}, lambda: expect(by_id(page, "name")).to_be_focused()),
        ("type", None, None, {"text": name}, lambda: expect(by_id(page, "name")).to_have_value(name)),
        ("hotkey", None, None, {"keys": "Control+Enter"}, lambda: expect(by_id(page, "log")).to_be_visible()),
        ("scroll", "log", None, {"direction": "down"}, lambda: expect(by_id(page, "board")).to_be_visible()),
        ("drag", "card", "drop", {}, lambda: expect(page.locator("#drop > #card")).to_be_visible()),
        ("click", "finish", None, {}, lambda: expect(by_id(page, "status")).to_have_text(name + " ✓")),
        ("done", None, None, {}, lambda: expect(by_id(page, "status")).to_have_text(name + " ✓")),
    )


def episode(page, output, rng, episode_id, split, lang, surface, mode):
    trajectory = mode == "trajectory"
    html, layout, theme, label, function, stage = render(rng, split, lang, surface, mode)
    page.set_content(html)
    private_ids = page.locator("[id]").evaluate_all("(elements) => elements.map(element => element.id)")
    public_ids = {key: f"n{value:08x}" for key, value in
                  zip(private_ids, rng.sample(range(2**32), len(private_ids)))}
    pt = lang == "pt"
    name = f'{("Aurora" if pt else "Maple")} {rng.randint(10, 99)}'
    if mode in {"literal", "compose"}:
        request, answer, text_verifier = typing_task(rng, lang, mode == "compose")
        instruction = (f"No campo Mensagem, complete o pedido: {request} Use Control+Enter no fim."
                       if pt else f"In the Message field, follow this request: {request} Use Control+Enter when finished.")
        field = by_id(page, "message")
        steps = (
            ("click", "message", None, {}, lambda: expect(field).to_be_focused()),
            ("type", None, None, {"text": answer}, lambda: expect(field).to_have_value(answer)),
            ("hotkey", None, None, {"keys": "Control+Enter"}, lambda: expect(field).to_be_disabled()),
            ("done", None, None, {}, lambda: expect(by_id(page, "status")).to_have_js_property("value", answer)),
        )
    elif trajectory:
        project, rename, field, history, card, destination, finish = stage
        instruction = (f'Abra {project} e escolha {rename}. Digite "{name}" em {field}, '
                       f'use Control+Enter, role {history} para baixo, arraste {card} para {destination} e clique em {finish}.'
                       if pt else f'Open {project}, select {rename}, type "{name}" in {field}, press Control+Enter, '
                       f'scroll {history} down, drag {card} to {destination}, and click {finish}.')
        steps = trajectory_steps(page, name)
    else:
        functional = mode == "functional" or mode == "absent" and rng.choice((False, True))
        instruction = ((f"Clique no controle que {function}." if pt else f"Click the control that {function}.")
                       if functional else (f'Clique em "{label}".' if pt else f'Click "{label}".'))
        if mode == "absent":
            locator = page.get_by_role("button", name=label, exact=True).or_(
                page.get_by_role("menuitem", name=label, exact=True))
            steps = (("not_found", None, None, {}, lambda: expect(locator).to_have_count(0)),)
        else:
            steps = (("click", "target", None, {},
                      lambda: expect(by_id(page, "target")).to_have_attribute("data-activated", "true")),)
    previous = []
    history_actions = []
    for step, (kind, start, end, arguments, check) in enumerate(steps):
        nodes = snapshot(page, public_ids)
        full, delta = serialize(nodes, previous or ())
        image = f"images/{episode_id}-{step}.png"
        page.screenshot(path=output / image, animations="disabled")
        action = {"action": kind, **arguments}
        verifier = {"action": kind, "arguments": arguments}
        if kind == "type" and mode in {"literal", "compose"}:
            verifier = {"action": kind, **text_verifier}
        if start:
            verifier["bbox"] = box(nodes, public_ids[start])
            action.update(center(verifier["bbox"]))
        if end:
            verifier["end_bbox"] = box(nodes, public_ids[end])
            action.update({f"end_{key}": value for key, value in center(verifier["end_bbox"]).items()})
        perform(page, action)
        check()
        if not binary_reward(action, verifier):
            raise RuntimeError("Oracle failed the exported verifier")
        after = snapshot(page, public_ids)
        yield {
            "episode": episode_id, "step": step, "split": split, "kind": mode,
            "layout": layout, "theme": f"{split}-{theme}", "surface": surface,
            "language": lang, "viewport": page.viewport_size,
            "device_scale_factor": page.evaluate("devicePixelRatio"),
            "instruction": instruction, "image": image, "tree": full, "delta": delta,
            "previous_tree": serialize(previous)[0] if previous else "",
            "history": history_actions.copy(), "action": action, "verifier": verifier,
            "verified": True, "outcome_delta": serialize(after, nodes)[1],
        }
        previous = nodes
        history_actions.append(action)


def generate(output, *, count=28, test_count=14, seed=42, browser_path=None):
    output = Path(output)
    (output / "images").mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=browser_path)
        try:
            for split, episodes in (("train", count), ("test", test_count)):
                rng = random.Random(seed + (1_000_003 if split == "test" else 0))
                surfaces = list(SURFACES)
                with (output / f"{split}.jsonl").open("w", encoding="utf-8") as stream:
                    for i in range(episodes):
                        mode = ("direct", "absent", "functional", "trajectory", "literal", "compose")[i % 6]
                        width, height = rng.choice(VIEWPORTS)
                        context = browser.new_context(viewport={"width": width, "height": height},
                                                      device_scale_factor=rng.choice((1, 1.25, 2)))
                        try:
                            rows = episode(context.new_page(), output, rng, f"{split}-{i:05}", split,
                                           ("pt", "en")[(i + i // 6 + int(mode == "compose")) % 2],
                                           surfaces[i % len(surfaces)], mode)
                            for row in rows:
                                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
                        finally:
                            context.close()
        finally:
            browser.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=Path("data"))
    parser.add_argument("--count", type=int, default=28, help="Training episodes")
    parser.add_argument("--test-count", type=int, default=14, help="Held-out episodes")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--browser-path")
    args = parser.parse_args()
    generate(args.output, count=args.count, test_count=args.test_count,
             seed=args.seed, browser_path=args.browser_path)
    print(f"Generated {args.count} train and {args.test_count} test episodes in {args.output}")


if __name__ == "__main__":
    main()
