import json
import re
import unicodedata

LITERALS = {
    "pt": ('Olá, João!\n"Até amanhã." ', 'Às 14h, na sala nº 3.\nTraga o relatório, por favor.', 'Sim, ação confirmada.'),
    "en": ('Hi, João!\n"See you tomorrow." ', 'At 2 p.m., in room #3.\nBring the draft, please.', 'Yes, receipt confirmed.'),
}
SLOTS = {
    "pt": (("amanhã", "amanhã"), ("sexta-feira", "sexta(?: feira)?"), ("segunda-feira", "segunda(?: feira)?")),
    "en": (("tomorrow", "tomorrow"), ("Friday", "friday"), ("Monday", "monday")),
}
RESCHEDULING = {
    "pt": re.compile(
        r"(?:remarc|reagend|reprogram|adi|mud)(?:ar|a|am|ad[ao]s?|ou|ando|ei|amos|em|e|arao|aremos|aria)"
        r"|remarqu(?:ei|e|em|emos)"
        r"|transfer(?:ir|i|e|em|iu|imos|iram|indo|id[ao]s?|iremos|irao|iria)"
    ),
    "en": re.compile(r"(?:reschedul|postpon)(?:e|es|ed|ing)|mov(?:e|es|ed|ing)"),
}
CANCELLATION = {
    "pt": re.compile(r"cancel(?:ar|a|am|ad[ao]s?|ou|ando|ei|amos|em|e|amento)"),
    "en": re.compile(r"cancel(?:s|l?ed|l?ing|l?ation)?"),
}


def typing_task(rng, language, compose):
    if not compose:
        literal = rng.choice(LITERALS[language])
        quote = json.dumps(literal, ensure_ascii=False)
        directive = "Digite literalmente" if language == "pt" else "Type this verbatim"
        return f"{directive} (JSON): {quote}", literal, {"arguments": {"text": literal}}
    slot, pattern = rng.choice(SLOTS[language])
    if language == "pt":
        instruction = f"Escreva um e-mail curto remarcando a reunião para {slot}."
        text = f"Olá! Precisamos remarcar a reunião para {slot}. Obrigado pela compreensão."
    else:
        instruction = f"Write a short email rescheduling the meeting to {slot}."
        text = f"Hi! We need to reschedule the meeting to {slot}. Thanks for understanding."
    return instruction, text, {"composition": {"language": language, "slot": pattern,
                                                "min_words": 8, "max_words": 45, "max_chars": 300}}


def fold(text):
    folded = "".join(c for c in unicodedata.normalize("NFD", text.casefold())
                     if not unicodedata.combining(c))
    return re.sub(r"[-‐‑–]", " ", folded)


def composition_matches(text, criteria):
    folded = fold(text)
    words = re.findall(r"\b[^\W\d_]+\b", folded)
    if not criteria["min_words"] <= len(words) <= criteria["max_words"] or len(text) > criteria["max_chars"]:
        return False
    wordset = set(words)
    language = criteria["language"]
    if any(CANCELLATION[language].fullmatch(word) for word in wordset):
        return False
    if not any(RESCHEDULING[language].fullmatch(word) for word in wordset):
        return False
    if language == "pt":
        if (len(wordset & {"ola", "a", "para", "que", "por", "da", "pelo", "obrigado", "obrigada"}) < 2
                or "reuniao" not in wordset):
            return False
    elif (len(wordset & {"hi", "hello", "the", "to", "for", "we", "thanks", "please"}) < 2
          or "meeting" not in wordset):
        return False
    return re.search(r"\b(?:" + fold(criteria["slot"]) + r")\b", folded) is not None
