import json
from dataclasses import asdict, dataclass


def normalize_box(box, width, height):
    return tuple(max(0, min(1000, round(v * 1000 / scale)))
                 for v, scale in zip(box, (width, height, width, height)))


@dataclass(frozen=True)
class Node:
    id: str
    role: str
    name: str
    bbox: tuple[int, int, int, int]
    parent: str | None = None
    focused: bool = False
    state: str = ""


def _line(node):
    data = asdict(node)
    if data["parent"] is None:
        del data["parent"]
    if not data["focused"]:
        del data["focused"]
    if not data["state"]:
        del data["state"]
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def serialize(nodes, previous=()):
    current = {node.id: node for node in nodes}
    old = {node.id: node for node in previous}
    full = "\n".join(_line(node) for node in nodes)
    changes = ["- " + json.dumps(key, ensure_ascii=False) for key in old if key not in current]
    for key, node in current.items():
        if key not in old:
            changes.append("+ " + _line(node))
        elif node != old[key]:
            changes.append("~ " + _line(node))
    return full, "\n".join(changes)
