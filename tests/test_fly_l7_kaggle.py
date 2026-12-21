import json
import shutil
import sys
from pathlib import Path

from train import fly_l7_kaggle as runner


def test_resume_export_from_output_directory(tmp_path, monkeypatch):
    output = tmp_path / "working"
    output.mkdir()
    adapter = tmp_path / "adapter"
    adapter.mkdir()
    shutil.make_archive(str(output / "fly-sft"), "zip", adapter)
    (output / "fly-run.json").write_text(json.dumps({"training_seconds": 42}))
    log = output / "fly-training.jsonl"
    log.write_text('{"step": 1}\n')
    monkeypatch.setattr(sys, "argv", ["fly_l7_kaggle", "--resume-export", "/kaggle/working"])
    monkeypatch.setattr(runner, "Path", lambda path: tmp_path / Path(path).name)
    monkeypatch.setattr(runner, "module", lambda *_: None)
    exports = []
    monkeypatch.setattr(runner, "export_ggufs", lambda *args: exports.append(args))

    runner.main()

    assert exports[0][1] == output
    assert exports[0][3] == {"training_seconds": 42}
    assert log.read_text() == '{"step": 1}\n'
