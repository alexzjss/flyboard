from html import escape

L10_MODES = ("bare_fill", "bare_type_into", "colon_pair", "value_first_pair", "positional_form",
             "second_page_message", "second_page_message_send", "next_after_fill", "keep_checked")


def form(rng, mode, literal):
    name, email, consent, onward, send = rng.choice((
        ("Nome", "E-mail", "Li o regulamento", "Continuar", "Finalizar"),
        ("Nome completo", "E-mail de trabalho", "Aceito as condições", "Avançar", "Concluir"),
    ))
    message = rng.choice(("Mensagem", "Observação", "Comentário"))
    title = rng.choice(("Ficha de inscrição", "Registro de contato", "Pedido interno"))
    second = mode in {"second_page_message", "second_page_message_send", "keep_checked"}
    html = (
        f'<!doctype html><meta charset="utf-8"><h1>{escape(title)}</h1>'
        f'<section id="first"{" hidden" if second else ""}>'
        f'<label>{escape(name)} <input id="name"></label><label>{escape(email)} <input id="email"></label>'
        f'<button id="next">{escape(onward)}</button></section>'
        f'<section id="second"{"" if second else " hidden"}><label>{escape(message)} '
        f'<textarea id="message"></textarea></label><label><input type="checkbox" id="consent"'
        f'{" checked" if mode == "keep_checked" else ""}>{escape(consent)}</label>'
        f'<button id="send">{escape(send)}</button><output id="status"></output></section>'
        '<script>const el=id=>document.getElementById(id);'
        'el("next").onclick=()=>{el("first").hidden=true;el("second").hidden=false;'
        'el("next").dataset.activated="true";};'
        'el("send").onclick=()=>{if(!el("consent").checked||!el("message").value)return;'
        'el("status").textContent="OK";el("send").dataset.activated="true";};</script>'
    )
    first = rng.choice(("Lívia Ramos", "João Lima", "Ari 東京", "Érica Santos")) if mode.startswith("bare_") else (
        literal(rng, "pt", multiline=False))
    address = f"contato{rng.randrange(100, 10000)}@local.test"
    set_name = ("set", "name", '"{v1}"')
    set_email = ("set", "email", '"{v2}"')
    check = ("toggle", "consent", "on")
    if mode == "bare_fill":
        return html, f"preencha {name} com {first}", [set_name], {"values": {"#name": first}}
    if mode == "bare_type_into":
        return html, f"digite {first} no campo {name}", [
            ("focus", "name", None), ("type", None, '"{v1}"'),
        ], {"values": {"#name": first}}
    if mode == "next_after_fill":
        return html, f"clique em {onward} depois de preencher {name} com «{first}»", [
            set_name, ("invoke", "next", None),
        ], {"values": {"#name": first}, "activated": "#next"}
    if mode == "keep_checked":
        return html, f"marque {consent}", [check], {"checks": {"#consent": True}}
    if second:
        request = f"escreva «{first}» em {message}"
        steps = [("focus", "message", None), ("type", None, '"{v1}"')]
        goal = {"values": {"#message": first}}
        if mode == "second_page_message_send":
            request += f", marque {consent} e clique em {send}"
            steps.extend((check, ("invoke", "send", None)))
            goal.update(checks={"#consent": True}, activated="#send")
        return html, request, steps, goal
    goal = {"values": {"#name": first, "#email": address}}
    if mode == "value_first_pair":
        return html, f"coloque «{address}» no {email} e «{first}» no {name}", [
            ("set", "email", '"{v1}"'), ("set", "name", '"{v2}"'),
        ], goal
    if mode == "colon_pair":
        return html, f"{name}: «{first}», {email}: «{address}»", [set_name, set_email], goal
    return html, f"preencha o formulário com «{first}» e «{address}»", [set_name, set_email], goal
