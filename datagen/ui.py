from html import escape

LAYOUTS = {"train": ("grid", "stack"), "test": ("reverse", "rail")}
THEMES = {
    "train": (("#e7eef8", "#fff", "#152138", "#195bb7"), ("#111720", "#222b38", "#eff5ff", "#79c5ff")),
    "test": (("#f7eddf", "#fff8ed", "#33251e", "#a04421"), ("#24192d", "#392a42", "#fff0ff", "#ed9de7")),
}
SURFACES = {
    "form": ("Cadastro", "Registration", "Enviar ficha", "Submit form", "envia a ficha", "submits the form"),
    "menu": ("Menu", "Menu", "Duplicar", "Duplicate", "faz uma cópia", "makes a copy"),
    "dialog": ("Janela", "Dialog", "Confirmar", "Confirm", "confirma a janela", "confirms the dialog"),
    "table": ("Tabela", "Table", "Ordenar", "Sort", "ordena os valores", "sorts the values"),
    "settings": ("Preferências", "Settings", "Modo silencioso", "Quiet mode", "silencia os avisos", "mutes notifications"),
    "files": ("Arquivos", "Files", "Nova pasta", "New folder", "cria uma pasta", "creates a folder"),
    "toolbar": ("Ferramentas", "Toolbar", "Imprimir", "Print", "imprime a página", "prints the page"),
}
ALTERNATIVES = {
    "form": (("Limpar campos", "Clear fields", "apaga os valores dos campos", "clears the field values"),
             ("Salvar rascunho", "Save draft", "guarda para enviar depois", "saves for later submission")),
    "menu": (("Mover", "Move", "muda o item de lugar", "moves the item"),
             ("Fixar", "Pin", "mantém o item no topo", "keeps the item at the top")),
    "dialog": (("Adiar", "Defer", "adia a decisão", "defers the decision"),
               ("Revisar", "Review", "abre a revisão", "opens the review")),
    "table": (("Filtrar", "Filter", "restringe os resultados", "filters the results"),
              ("Agrupar", "Group", "reúne linhas semelhantes", "groups similar rows")),
    "settings": (("Reduzir brilho", "Dim display", "reduz o brilho", "dims the display"),
                 ("Aumentar contraste", "Increase contrast", "deixa o texto mais legível", "makes text easier to read")),
    "files": (("Renomear pasta", "Rename folder", "muda o nome da pasta", "renames the folder"),
              ("Mover pasta", "Move folder", "transfere a pasta", "moves the folder")),
    "toolbar": (("Visualizar", "Preview", "mostra uma prévia da página", "previews the page"),
                ("Compartilhar", "Share", "abre as opções de compartilhamento", "opens sharing options")),
}


def render(rng, split, lang, surface, mode):
    pt = lang == "pt"
    layout = rng.choice(LAYOUTS[split])
    theme = rng.randrange(2)
    bg, panel, ink, accent = THEMES[split][theme]
    offset = 0 if pt else 1
    title = SURFACES[surface][offset]
    options = (SURFACES[surface][2:], *ALTERNATIVES[surface])
    requested = rng.randrange(len(options))
    label, function = options[requested][offset::2]
    other = [i for i in range(len(options)) if i != requested]
    shown = other if mode == "absent" else [requested, rng.choice(other)]

    def control(index):
        visible = escape(options[index][offset])
        role = "role=menuitem" if surface == "menu" else ""
        identifier = "target" if index == requested else f"option-{index}"
        icon = f'<span aria-hidden="true">{("⎙", "◉", "↗")[index]}</span> ' if surface == "toolbar" else ""
        return f'<button id="{identifier}" {role} aria-label="{visible}">{icon}{visible}</button>'
    content = {
        "form": '<label>Email <input id="email" type="email" placeholder="exemplo@local.test"></label>',
        "menu": '<button id="back">←</button> <button id="more">⋯</button>',
        "dialog": f'<p>{("Aplicar alterações?" if pt else "Apply changes?")}</p>',
        "table": f'<table><tr><th>{("Nome" if pt else "Name")}</th><th>ID</th></tr><tr><td>Delta</td><td>42</td></tr><tr><td>Beta</td><td>15</td></tr></table>',
        "settings": f'<label><input id="alerts" type="checkbox" checked> {("Alertas" if pt else "Alerts")}</label>',
        "files": '<ul><li>◫ Notas.txt</li><li>◫ rascunho.pdf</li><li>▣ Imagens</li></ul>',
        "toolbar": '<button id="zoom" aria-label="Zoom">⊕</button> <button id="help" aria-label="Help">ⓘ</button>',
    }[surface]
    actions = [*(control(index) for index in shown), f'<button id="cancel">{("Cancelar" if pt else "Cancel")}</button>']
    rng.shuffle(actions)
    stage = ("Projeto", "Renomear", "Novo nome", "Histórico", "Cartão", "Destino", "Concluir") if pt else (
        "Project", "Rename", "New name", "History", "Card", "Destination", "Finish")
    if mode in {"literal", "compose"}:
        field = "Mensagem" if pt else "Message"
        body = f'<label for="message">{field}</label><br><textarea id="message" rows="5"></textarea><output id="status" aria-label="{field}"></output>'
    elif mode == "trajectory":
        project, rename, new_name, history, card, destination, finish = stage
        body = f'''<button id="menu" aria-expanded="false">{project}</button>
        <div id="menu-items" role="menu" aria-label="{project}" hidden>
        <button id="rename" role="menuitem">{rename}</button></div>
        <div id="editor" role="dialog" aria-label="{rename}" hidden>
        <label for="name">{new_name}</label> <input id="name"></div>
        <div id="log" role="region" aria-label="{history}" tabindex="0" hidden>
        <div>{history}</div><div class="space"></div><div>✓</div></div>
        <div id="board" role="group" aria-label="{project}" hidden>
        <button id="card" draggable="true">{card}</button>
        <div id="drop" role="region" aria-label="{destination}">{destination}</div></div>
        <button id="finish" hidden>{finish}</button><output id="status" aria-label="{project}"></output>'''
    else:
        role = {"menu": "menu", "toolbar": "toolbar", "dialog": "dialog"}.get(surface, "region")
        body = f'<section id="surface" role="{role}" aria-label="{title}"><div>{content}</div><div class="actions">{"".join(actions)}</div></section><output id="status" aria-label="{title}"></output>'
    styles = {
        "grid": ".shell{display:grid;grid-template-columns:1fr 3fr;gap:14px}",
        "stack": "aside{margin-bottom:10px}.actions{justify-content:flex-end}",
        "reverse": ".shell{display:flex;flex-direction:row-reverse;gap:20px} main{flex:1}",
        "rail": ".shell{margin:0 auto;max-width:560px}.actions{flex-direction:column;align-items:flex-start}",
    }[layout]
    return f'''<!doctype html><html lang="{lang}"><meta charset="utf-8"><style>
    :root{{color-scheme:{"dark" if theme else "light"}; --accent:{accent}}}
    body{{font:{rng.choice((14, 16, 18))}px system-ui;background:{bg};color:{ink};margin:{rng.randint(14, 36)}px}}
    main,aside{{background:{panel};border-radius:{rng.randrange(4,17)}px;padding:16px}}
    header{{margin-bottom:12px;font-size:1.2em;font-weight:bold}}
    button,input,textarea{{font:inherit;padding:6px 10px;border:1px solid var(--accent);border-radius:6px}}
    textarea{{width:min(92%, 400px);resize:none}}
    button{{cursor:pointer;color:inherit;background:transparent;margin:2px}}
    button:focus,input:focus{{outline:2px solid var(--accent)}}
    .actions,#board:not([hidden]){{display:flex;gap:12px;margin-top:12px}}
    #drop{{border:2px dashed var(--accent);padding:8px}}
    #log{{height:73px;overflow:auto;border:1px solid var(--accent);max-width:320px}}
    .space{{height:300px}} th,td{{text-align:left;padding:4px 10px}} {styles}
    </style><header id="heading" role="heading" aria-level="1">{title}</header>
    <div class="shell"><aside>{("Área de trabalho" if pt else "Workspace")}</aside><main>{body}</main></div>
    <script>
    const el = id => document.getElementById(id);
    const show = id => el(id).hidden = false;
    const hide = id => el(id).hidden = true;
    if (el('message')) {{
        el('message').onkeydown = e => {{
            if (e.ctrlKey && e.key === 'Enter') {{
                e.preventDefault(); el('status').value = el('message').value; el('message').disabled = true;
            }}
        }};
    }} else if (el('surface')) {{
        for (const button of el('surface').querySelectorAll('.actions button')) {{
            button.onclick = () => {{button.dataset.activated = 'true'; el('status').value = '✓';}};
        }}
    }} else {{
        el('menu').onclick = () => {{show('menu-items'); el('menu').setAttribute('aria-expanded','true');}};
        el('rename').onclick = () => {{hide('menu-items'); el('menu').setAttribute('aria-expanded','false'); show('editor'); el('name').focus();}};
        el('name').onkeydown = e => {{
            if (e.ctrlKey && e.key === 'Enter' && el('name').value) {{
                el('status').value = el('name').value; hide('editor'); show('log');
            }}
        }};
        el('log').onscroll = () => {{if (el('log').scrollTop > 40) show('board');}};
        el('card').ondragstart = e => e.dataTransfer.setData('text/plain','card');
        el('drop').ondragover = e => e.preventDefault();
        el('drop').ondrop = e => {{
            e.preventDefault();
            if (e.dataTransfer.getData('text/plain') === 'card') {{
                el('drop').append(el('card')); show('finish');
            }}
        }};
        el('finish').onclick = () => el('status').value += ' ✓';
    }}
    </script></html>''', layout, theme, label, function, stage


READ_DOM = """() => Array.from(document.querySelectorAll('[id]')).flatMap(element => {
    const r = element.getBoundingClientRect();
    if (!r.width || !r.height || r.right <= 0 || r.bottom <= 0 ||
        r.left >= innerWidth || r.top >= innerHeight || getComputedStyle(element).visibility !== 'visible') return [];
    const label = element.getAttribute('aria-label') || element.labels?.[0]?.innerText ||
      (element.matches('button,[role=heading]') ? element.innerText : '');
    const state = [
      element.getAttribute('aria-expanded')?.replace(/.*/, v => 'expanded=' + v),
      element.matches('[type=checkbox]') ? 'checked=' + element.checked : null,
      element.matches('input:not([type=checkbox]),textarea,output') && element.value ? 'value=' + element.value : null,
      element.dataset.activated ? 'activated' : null,
      element.disabled ? 'disabled' : null,
      element.scrollTop ? 'scroll=' + element.scrollTop : null
    ].filter(Boolean).join(';');
    return [{
      id: element.id, parent: element.parentElement.closest('[id]')?.id ?? null,
      role: element.getAttribute('role') || ({BUTTON:'button',INPUT:element.type==='checkbox'?'checkbox':'textbox',TEXTAREA:'textbox',OUTPUT:'status'}[element.tagName] ?? 'group'),
      name: label.trim(), bbox: [r.left,r.top,r.right,r.bottom], focused: element === document.activeElement, state
    }];
})"""
