import json
import os
import re

from PIL import Image

from datagen.generate import generate
from datagen.reward import binary_reward
from datagen.ui import ALTERNATIVES, SURFACES


def read_jsonl(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_verified_chromium_episodes(tmp_path):
    generate(tmp_path, count=12, test_count=8, seed=7, browser_path=os.environ.get("FLYBOARD_BROWSER"))
    train, test = (read_jsonl(tmp_path / f"{split}.jsonl") for split in ("train", "test"))
    assert (len(train), len(test)) == (38, 21)
    for key in ("layout", "theme", "episode"):
        assert {row[key] for row in train}.isdisjoint(row[key] for row in test)
    assert {row["surface"] for row in train} == SURFACES.keys()
    assert {row["language"] for row in train if row["kind"] == "trajectory"} == {"pt", "en"}
    assert len({row["device_scale_factor"] for row in train}) > 1
    assert len({tuple(row["viewport"].values()) for row in train}) > 1
    for row in train + test:
        assert row["verified"] and binary_reward(row["action"], row["verifier"])
        assert row["tree"] and (row["delta"] or row["step"])
        for tree in (row["tree"], row["previous_tree"], row["delta"], row["outcome_delta"]):
            for line in tree.splitlines():
                if line.startswith("- "):
                    ids = [json.loads(line[2:])]
                else:
                    node = json.loads(line[2:] if line.startswith(("+ ", "~ ")) else line)
                    assert node.keys() <= {"id", "parent", "role", "name", "bbox", "focused", "state"}
                    ids = [node["id"]] + ([node["parent"]] if "parent" in node else [])
                assert all(re.fullmatch(r"n[0-9a-f]{8}", identifier) for identifier in ids)
        if row["kind"] in {"direct", "functional", "absent"}:
            options = (SURFACES[row["surface"]][2:], *ALTERNATIVES[row["surface"]])
            visible_names = {json.loads(line)["name"] for line in row["tree"].splitlines()}
            offset = int(row["language"] == "en")
            localized = [option[offset::2] for option in options]
            requested = next(label for label, function in localized
                             if label in row["instruction"] or function in row["instruction"])
            assert (requested in visible_names) == (row["kind"] != "absent")
            assert len(visible_names & {label for label, _ in localized}) == 2
        with Image.open(tmp_path / row["image"]) as image:
            assert abs(image.width - row["viewport"]["width"] * row["device_scale_factor"]) <= 1
    steps = [row for row in test if row["kind"] == "trajectory"]
    assert [s["action"]["action"] for s in steps] == [
        "click", "click", "type", "hotkey", "scroll", "drag", "click", "done",
    ]
    assert "focused" in steps[1]["outcome_delta"]
    assert "value=" in steps[2]["outcome_delta"]
    assert "scroll=" in steps[4]["outcome_delta"]
    destination = next(json.loads(line) for line in steps[5]["tree"].splitlines()
                       if json.loads(line)["name"] in {"Destino", "Destination"})
    assert f'"parent":"{destination["id"]}"' in steps[5]["outcome_delta"]
    assert steps[1]["outcome_delta"] == steps[2]["delta"]
    assert any(row["action"]["action"] == "not_found" and "bbox" not in row["verifier"] for row in test)
    for kind in ("literal", "compose"):
        typed = [row for row in train if row["kind"] == kind and row["action"]["action"] == "type"]
        assert {row["language"] for row in typed} == {"pt", "en"}
        for row in typed:
            assert '"focused":true' in row["tree"]
            assert row["history"][0]["action"] == "click"
            assert row["kind"] != "compose" or row["action"]["text"] not in row["instruction"]
            assert binary_reward(row["action"], row["verifier"]) == 1
