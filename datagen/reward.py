from datagen.actions import parse_action, validate
from datagen.typing_tasks import composition_matches


def inside(action, bbox, end=False):
    x, y = (action["end_x"], action["end_y"]) if end else (action["x"], action["y"])
    x0, y0, x1, y1 = bbox
    return x0 <= x <= x1 and y0 <= y <= y1


def binary_reward(prediction, verifier):
    try:
        action = parse_action(prediction) if isinstance(prediction, str) else validate(prediction)
    except ValueError:
        return 0
    if action["action"] != verifier["action"]:
        return 0
    if "bbox" in verifier and not inside(action, verifier["bbox"]):
        return 0
    if "end_bbox" in verifier and not inside(action, verifier["end_bbox"], end=True):
        return 0
    if "composition" in verifier and not composition_matches(action["text"], verifier["composition"]):
        return 0
    return int(all(action[key] == value for key, value in verifier.get("arguments", {}).items()))
