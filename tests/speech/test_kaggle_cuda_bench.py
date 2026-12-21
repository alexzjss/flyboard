from pathlib import Path
from unittest.mock import Mock

from flyboard.speech.kaggle_cuda_bench import build_server


def test_build_server_reuses_checkout_on_rerun(monkeypatch, tmp_path):
    def run(*args, **kwargs):
        if args[:2] == ("git", "clone"):
            (Path(args[-1]) / ".git").mkdir(parents=True)

    command = Mock(side_effect=run)
    monkeypatch.setattr("flyboard.speech.kaggle_cuda_bench.run", command)

    expected = tmp_path / "whisper-build" / "bin" / "whisper-server"
    assert build_server(tmp_path, tmp_path) == expected
    assert build_server(tmp_path, tmp_path) == expected
    assert [call.args[:2] for call in command.call_args_list] == [
        ("git", "clone"), ("cmake", "-S"), ("cmake", "--build"),
        ("cmake", "-S"), ("cmake", "--build"),
    ]
