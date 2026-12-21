import json
import re

FIELDS = {
    "click": {"x": "integer", "y": "integer"},
    "double_click": {"x": "integer", "y": "integer"},
    "right_click": {"x": "integer", "y": "integer"},
    "drag": dict.fromkeys(("x", "y", "end_x", "end_y"), "integer"),
    "type": {"text": "string"},
    "hotkey": {"keys": "string"},
    "scroll": {"x": "integer", "y": "integer", "direction": "string"},
    "wait": {},
    "done": {},
    "not_found": {},
    "ask_user": {"question": "string"},
}
DESCRIPTIONS = {
    "click": "Click at (x, y) coordinates",
    "double_click": "Double click at (x, y)",
    "right_click": "Right click at (x, y)",
    "drag": "Drag from (x, y) to (end_x, end_y)",
    "type": "Type text into the focused field",
    "hotkey": "Press a key or combination, e.g. Control+Enter",
    "scroll": "Scroll at (x, y) in direction up or down",
    "wait": "Wait for the UI to settle",
    "done": "Report the requested task complete",
    "not_found": "Report that the requested target is not visible",
    "ask_user": "Ask a question when the request is ambiguous",
}


def tool_schema():
    return [
        {"type": "function", "function": {
            "name": name, "description": DESCRIPTIONS[name],
            "parameters": {
                "type": "object", "additionalProperties": False, "required": list(fields),
                "properties": {
                    key: ({"type": kind, "minimum": 0, "maximum": 1000,
                           "description": f"{key} coordinate as integer in [0, 1000]"}
                          if kind == "integer" else
                          {"type": kind, **({"enum": ["up", "down"]} if key == "direction" else {})})
                    for key, kind in fields.items()
                },
            },
        }} for name, fields in FIELDS.items()
    ]


def validate(action):
    if not isinstance(action, dict) or not isinstance(action.get("action"), str):
        raise ValueError("Expected an action object")
    name = action["action"]
    if name not in FIELDS or action.keys() != FIELDS[name].keys() | {"action"}:
        raise ValueError("Invalid action or arguments")
    for key, kind in FIELDS[name].items():
        value = action[key]
        if kind == "integer" and (type(value) is not int or not 0 <= value <= 1000):
            raise ValueError(f"Invalid coordinate: {key}")
        if kind == "string" and (not isinstance(value, str) or not value or
                                 "<|" in value or "</parameter>" in value):
            raise ValueError(f"Invalid string: {key}")
    if name == "scroll" and action["direction"] not in {"up", "down"}:
        raise ValueError("Invalid scroll direction")
    return action


def native(action):
    name = validate(action)["action"]
    args = "".join(f"<parameter={key}>\n{action[key]}\n</parameter>\n" for key in FIELDS[name])
    return f"<tool_call>\n<function={name}>\n{args}</function>\n</tool_call>"


def parse_action(text):
    text = text.strip()
    if text.startswith("<think>") and "</think>" in text:
        text = text.split("</think>", 1)[1].strip()
    if text.startswith("{"):
        def unique(items):
            if len(dict(items)) != len(items):
                raise ValueError("Duplicate JSON keys")
            return dict(items)

        return validate(json.loads(text, object_pairs_hook=unique))
    match = re.fullmatch(r"<tool_call>\s*<function=(\w+)>(.*?)</function>\s*</tool_call>", text, re.S)
    if not match or match[1] not in FIELDS:
        raise ValueError("Expected one Holo function call or JSON action")
    name, args = match.groups()
    pattern = r"<parameter=(\w+)>\r?\n(.*?)\r?\n</parameter>"
    pairs = re.findall(pattern, args, re.S)
    if re.sub(pattern, "", args, flags=re.S).strip() or len(dict(pairs)) != len(pairs):
        raise ValueError("Invalid function arguments")
    result = {"action": name}
    for key, value in pairs:
        if key not in FIELDS[name]:
            raise ValueError(f"Unexpected parameter: {key}")
        result[key] = int(value) if FIELDS[name][key] == "integer" else value
    return validate(result)
