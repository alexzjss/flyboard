import hashlib
import importlib.util
import sys
from pathlib import Path

MODULE_PATH = Path(__file__).parents[1] / "scripts" / "fetch_models.py"
spec = importlib.util.spec_from_file_location("fetch_models", MODULE_PATH)
fetch_models = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = fetch_models
spec.loader.exec_module(fetch_models)


def model_spec(source: Path) -> fetch_models.ModelFile:
    payload = source.read_bytes()
    return fetch_models.ModelFile(
        key="fixture",
        url=source.resolve().as_uri(),
        path="fixture/model.bin",
        sha256=hashlib.sha256(payload).hexdigest(),
        size=len(payload),
        description="fixture",
    )


def test_fetch_models_downloads_then_second_run_is_present(tmp_path):
    source = tmp_path / "source.bin"
    source.write_bytes(b"modelo local com acentuacao" * 100)
    model_dir = tmp_path / "models"
    item = model_spec(source)

    assert fetch_models.fetch_file(item, model_dir) == "downloaded"
    assert (model_dir / item.path).read_bytes() == source.read_bytes()
    source.write_bytes(b"changed")
    assert fetch_models.fetch_file(item, model_dir) == "present"


def test_fetch_models_replaces_a_corrupt_file(tmp_path):
    source = tmp_path / "source.bin"
    source.write_bytes(b"correct bytes")
    model_dir = tmp_path / "models"
    item = model_spec(source)
    target = model_dir / item.path
    target.parent.mkdir(parents=True)
    target.write_bytes(b"corrupt")

    assert fetch_models.fetch_file(item, model_dir) == "downloaded"
    assert target.read_bytes() == b"correct bytes"


def test_vision_download_stages_and_publishes_both_gguf_files(tmp_path, monkeypatch):
    calls = []

    def download(command, *, check):
        calls.append(command)
        assert check and command[1:5] == ["datasets", "download", "-d", fetch_models.VISION_DATASET]
        directory = Path(command[command.index("-p") + 1])
        for name in fetch_models.VISION_FILES:
            (directory / name).write_bytes(b"GGUF" + bytes(20))

    monkeypatch.setattr(fetch_models.subprocess, "run", download)
    assert fetch_models.fetch_vision(tmp_path) == "downloaded"
    assert fetch_models.fetch_vision(tmp_path) == "present"
    assert len(calls) == 1
    assert {p.name for p in (tmp_path / "flyboard").iterdir()} == set(fetch_models.VISION_FILES.values())
