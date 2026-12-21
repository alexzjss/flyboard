from html import escape

from flyboard.models.prompts import data

FORM_MODES = {"multi_fill", "reverse_fill", "check_click"}


def form(rng, mode, lang, literal):
    pt = lang == "pt"
    heading = rng.choice(("Cadastro de equipe", "Ficha de contato", "Inscrição interna") if pt else
                         ("Team registration", "Contact details", "Internal enrollment"))
    names = rng.choice((("Nome", "Nome social", "E-mail", "E-mail alternativo"),
                        ("Nome", "Nome da equipe", "E-mail", "E-mail de trabalho")) if pt else
                       (("Name", "Display name", "Email", "Alternate email"),
                        ("Name", "Team name", "Email", "Work email")))
    consent = rng.choice(("Aceito os termos", "Li o regulamento", "Confirmo a autorização") if pt else
                         ("Accept terms", "Read the rules", "Authorize submission"))
    button = rng.choice(("Próximo", "Enviar", "Continuar") if pt else ("Next", "Send", "Continue"))
    fields = list(enumerate(names))
    if rng.randrange(2):
        rng.shuffle(fields)
    tags = "".join(f'<label>{escape(name)} <input id="f{i}"></label>' for i, name in fields)
    tags += f'<label><input type="checkbox" id="consent">{escape(consent)}</label>'
    html = (f'<!doctype html><meta charset="utf-8"><h1>{escape(heading)}</h1>'
            '<style>body{margin:24px;font:16px sans-serif} label{display:block;margin:12px}</style>'
            f'{tags}<button id="submit">{escape(button)}</button><output id="status"></output>'
            '<script>const byId=id=>document.getElementById(id);'
            'byId("submit").onclick=()=>{'
            + ('if(!byId("consent").checked)return;' if mode == "check_click" else '')
            + 'byId("status").textContent="OK";byId("submit").dataset.activated="true";};</script>')
    click = (f"clique em {button}" if pt else f"click {button}")
    if mode == "check_click":
        request = f"Marque {consent} e {click}" if pt else f"Check {consent} and {click}"
        return html, request, [("toggle", "consent", "on"), ("invoke", "submit", None)], {
            "activated": "#submit", "checked": "#consent",
        }
    indices = [2, 0] if mode == "reverse_fill" else rng.sample(range(4), rng.choice((2, 3)))
    values = {f"#f{i}": f"{rng.randrange(100, 10000)} · {literal(rng, lang, multiline=False)}" for i in indices}
    if mode == "reverse_fill":
        parts = [(f'em {names[i]} {"coloque " if n == 0 else ""}«{values[f"#f{i}"]}»' if pt else
                  f'in {names[i]} put «{values[f"#f{i}"]}»') for n, i in enumerate(indices)]
    else:
        parts = [f'{names[i]} {"com" if pt else "with"} «{values[f"#f{i}"]}»' for i in indices]
    join = " e " if pt else " and "
    request = join.join(parts) if mode == "reverse_fill" else ("Preencha " if pt else "Fill ") + join.join(parts)
    steps = [("set", f"f{i}", f'"{{v{n}}}"') for n, i in enumerate(indices, 1)]
    goal = {"values": values}
    if mode == "multi_fill" and rng.randrange(4):
        request += join + click
        steps.append(("invoke", "submit", None))
        goal["activated"] = "#submit"
    return html, request, steps, goal


def visual_scene(rng, lang, name, directory, platform):
    colors = (("red", "vermelho", "#ce303b"), ("blue", "azul", "#244ac9"),
              ("green", "verde", "#1b8d55"), ("orange", "laranja", "#e58720"),
              ("purple", "roxo", "#8f38bb"))
    shapes = (("circle", "círculo", "50%", ""), ("square", "quadrado", "0", ""),
              ("triangle", "triângulo", "0", "clip-path:polygon(50% 0,100% 100%,0 100%)"))
    options = [(c, s) for c in colors for s in shapes]
    rng.shuffle(options)
    count = rng.randrange(3, 9)
    absent = not rng.randrange(8)
    viewport = platform.page.viewport_size
    width, height = viewport["width"], viewport["height"]
    bg = rng.choice(("#f8f8fc", "#e4edf4", "#252635", "#383a42"))
    columns, rows = rng.choice(((3, 3), (4, 2), (2, 4)))
    cells = rng.sample(range(columns * rows), count)
    parts = [f'<!doctype html><style>body{{background:{bg}}}i{{position:absolute}}</style>']
    for index, (cell, (color, shape)) in enumerate(zip(cells, options, strict=False)):
        cell_w, cell_h = width // columns, height // rows
        size = rng.randrange(30, min(cell_w, cell_h, 112))
        x = (cell % columns) * cell_w + rng.randrange(cell_w - size)
        y = (cell // columns) * cell_h + rng.randrange(cell_h - size)
        parts.append(f'<i id="shape{index}" style="left:{x}px;top:{y}px;width:{size}px;height:{size}px;'
                     f'background:{color[2]};border-radius:{shape[2]};{shape[3]}"></i>')
    selected = count if absent else rng.randrange(count)
    color, shape = options[selected]
    description = f"{shape[1]} {color[1]}" if lang == "pt" else f"{color[0]} {shape[0]}"
    html = "".join(parts)
    platform.page.set_content(html)
    image = f"images/{name}.png"
    (directory / image).write_bytes(platform.screenshot())
    bbox = None
    target = "null"
    if not absent:
        box = platform.page.locator(f"#shape{selected}").bounding_box()
        x, y, w, h = (box[key] for key in ("x", "y", "width", "height"))
        bbox = [x, y, x + w, y + h]
        target = data(x=round((x + w / 2) * 1000 / width), y=round((y + h / 2) * 1000 / height))
    return {"task": "ground", "request": description, "prompt": data(description=description),
            "target": target, "image": image, "size": [width, height], "bbox": bbox, "html": html}
