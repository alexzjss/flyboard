import json
from html import escape

from flyboard.models.prompts import data

FORM_MODES = {"multi_fill", "reverse_fill", "check_click", "form_extra", "neighbor_absent"}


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
    if mode == "neighbor_absent":
        button = rng.choice(("Próximo", "Continuar") if pt else ("Next", "Continue"))
    else:
        button = rng.choice(("Próximo", "Enviar", "Continuar") if pt else ("Next", "Send", "Continue"))
    fields = list(enumerate(names))
    extra = rng.choice(("click", "paraphrase", "fill_click", "on", "off", "declarative", "equal", "reverse"))
    if rng.randrange(2):
        rng.shuffle(fields)
    tags = "".join(f'<label>{escape(name)} <input id="f{i}"></label>' for i, name in fields)
    checked = " checked" if mode == "form_extra" and extra == "off" else ""
    tags += f'<label><input type="checkbox" id="consent"{checked}>{escape(consent)}</label>'
    html = (f'<!doctype html><meta charset="utf-8"><h1>{escape(heading)}</h1>'
            '<style>body{margin:24px;font:16px sans-serif} label{display:block;margin:12px}</style>'
            f'{tags}<button id="submit">{escape(button)}</button><output id="status"></output>'
            '<script>const byId=id=>document.getElementById(id);'
            'byId("submit").onclick=()=>{'
            + ('if(!byId("consent").checked)return;' if mode == "check_click" else '')
            + 'byId("status").textContent="OK";byId("submit").dataset.activated="true";};</script>')
    click = (f"clique em {button}" if pt else f"click {button}")
    if mode == "neighbor_absent":
        if rng.randrange(2):
            value = literal(rng, lang, multiline=False)
            request = rng.choice((f'Escreva «{value}» no campo Mensagem', f'Preencha Mensagem com «{value}»')
                                 if pt else (f'Write «{value}» in Message', f'Fill Message with «{value}»'))
        else:
            request = rng.choice(("Clique em Enviar", "Acione o botão Enviar") if pt else
                                 ("Click Send", "Activate the Send button"))
        return html, request, [], {}
    if mode == "check_click":
        request = f"Marque {consent} e {click}" if pt else f"Check {consent} and {click}"
        if pt and rng.randrange(2):
            request = f"Confirme {consent} e prossiga usando {button}"
            if consent == "Aceito os termos" and button == "Enviar":
                request = "Aceite os termos e envie"
        return html, request, [("toggle", "consent", "on"), ("invoke", "submit", None)], {
            "activated": "#submit", "checks": {"#consent": True},
        }
    if mode == "form_extra":
        if extra in {"click", "paraphrase"}:
            request = click if extra == "click" else (
                f"Avance para a próxima etapa com {button}" if pt else f"Proceed using {button}")
            if extra == "paraphrase" and button in {"Próximo", "Next"}:
                request = "Avance para a próxima etapa" if pt else "Proceed to the next stage"
            return html, request, [("invoke", "submit", None)], {"activated": "#submit"}
        if extra in {"on", "off"}:
            verb = ("Marque" if extra == "on" else "Desmarque") if pt else (
                "Check" if extra == "on" else "Uncheck")
            return html, f"{verb} {consent}", [("toggle", "consent", extra)], {
                "checks": {"#consent": extra == "on"},
            }
        if extra == "reverse":
            mode = "reverse_fill"
        else:
            field = names[0]
            value = field if extra == "equal" else literal(rng, lang, multiline=False)
            quoted = f"«{value}»"
            goal = {"values": {"#f0": value}}
            steps = [("set", "f0", '"{v1}"')]
            if extra == "declarative" and pt:
                request = f"O {field.lower()} é {quoted}"
            else:
                request = f"Escreva {quoted} no campo {field}" if pt else f"Write {quoted} in {field}"
            if extra == "fill_click":
                request += (" e " if pt else " and ") + click
                steps.append(("invoke", "submit", None))
                goal["activated"] = "#submit"
            return html, request, steps, goal
    indices = [2, 0] if mode == "reverse_fill" else rng.sample(range(4), rng.choice((2, 3)))
    values = {f"#f{i}": f"{rng.randrange(100, 10000)} · {literal(rng, lang, multiline=False)}" for i in indices}
    if mode == "reverse_fill" and rng.randrange(2):
        parts = [(f'em {names[i]} {"coloque " if n == 0 else ""}«{values[f"#f{i}"]}»' if pt else
                  f'in {names[i]} put «{values[f"#f{i}"]}»') for n, i in enumerate(indices)]
    else:
        parts = [f'{names[i]} {"com" if pt else "with"} «{values[f"#f{i}"]}»' for i in indices]
        mode = "multi_fill" if mode == "multi_fill" else "reverse_standard"
    join = " e " if pt else " and "
    request = join.join(parts) if mode == "reverse_fill" else ("Preencha " if pt else "Fill ") + join.join(parts)
    steps = [("set", f"f{i}", f'"{{v{n}}}"') for n, i in enumerate(indices, 1)]
    goal = {"values": values}
    if mode == "multi_fill" and rng.randrange(4):
        request += join + click
        steps.append(("invoke", "submit", None))
        goal["activated"] = "#submit"
    return html, request, steps, goal


def visual_scene(rng, lang, name, directory, platform, *, absent=None, embedded=False, varied=False):
    colors = (("red", "vermelho", "#ce303b"), ("blue", "azul", "#244ac9"),
              ("green", "verde", "#1b8d55"), ("orange", "laranja", "#e58720"),
              ("purple", "roxo", "#8f38bb"))
    shapes = (("circle", "círculo", "50%", ""), ("square", "quadrado", "0", ""),
              ("triangle", "triângulo", "0", "clip-path:polygon(50% 0,100% 100%,0 100%)"))
    options = [(c, s) for c in colors for s in shapes]
    rng.shuffle(options)
    count = rng.randrange(3, 9)
    if absent is None:
        absent = not rng.randrange(8)
    viewport = platform.page.viewport_size
    width, height = viewport["width"], viewport["height"]
    bg = rng.choice(("#f8f8fc", "#e4edf4", "#252635", "#383a42"))
    columns, rows = rng.choice(((3, 3), (4, 2), (2, 4)))
    left, top, right, bottom = 0, 48 if embedded else 0, width, height
    if varied:
        bg = rng.choice(("#fdf9ec", "#edf5eb", "#181525", "#263836", bg))
        columns, rows = rng.choice(((2, 4), (4, 2), (3, 3), (5, 2), (2, 5), (4, 3), (3, 4)))
        left, top, right, bottom = rng.choice((
            (0, 48, width, height), (width // 5, 48, width, height),
            (0, 48, width * 4 // 5, height), (0, height // 5, width, height * 4 // 5),
        ))
    cells = rng.sample(range(columns * rows), count)
    parts = [f'<!doctype html><style>body{{background:{bg}}}i{{position:absolute}}</style>']
    if embedded:
        heading, tools = (("Painel de desenho", "Arquivo · Editar · Exibir") if lang == "pt"
                          else ("Drawing board", "File · Edit · View"))
        parts.append('<style>header{background:#202636;color:white;padding:12px;'
                     'font:16px system-ui}small{margin-left:2em}body{margin:0}</style>'
                     f'<header>{heading}<small>{tools}</small></header>')
    if varied:
        parts.append(f'<div style="position:absolute;left:{left}px;top:{top}px;right:{width-right}px;'
                     f'bottom:{height-bottom}px;border:1px solid #8888"></div>')
    for index, (cell, (color, shape)) in enumerate(zip(cells, options, strict=False)):
        cell_w, cell_h = (right - left) // columns, (bottom - top) // rows
        size = rng.randrange(16 if varied else 24 if embedded else 30,
                             min(cell_w, cell_h, 166 if varied else 128 if embedded else 112))
        x = left + (cell % columns) * cell_w + rng.randrange(cell_w - size)
        y = top + (cell // columns) * cell_h + rng.randrange(cell_h - size)
        parts.append(f'<i id="shape{index}" style="left:{x}px;top:{y}px;width:{size}px;height:{size}px;'
                     f'background:{color[2]};border-radius:{shape[2]};{shape[3]}"></i>')
    selected = count if absent else rng.randrange(count)
    color, shape = options[selected]
    description = f"{shape[1]} {color[1]}" if lang == "pt" else f"{color[0]} {shape[0]}"
    if embedded:
        description = rng.choice((description, f"controle {description} no painel", f"forma: {description}")
                                 if lang == "pt" else
                                 (description, f"{description} control on the board", f"shape: {description}"))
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
        target = json.dumps({"x": round((x + w / 2) * 1000 / width),
                             "y": round((y + h / 2) * 1000 / height)}, separators=(",", ":"))
    return {"task": "ground", "request": description, "prompt": data(description=description),
            "target": target, "image": image, "size": [width, height], "bbox": bbox, "html": html}
