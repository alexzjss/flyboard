from __future__ import annotations

import csv
import io
import os
import socket
import sys
from dataclasses import replace
from pathlib import Path
from threading import Event
from time import perf_counter, sleep
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from flyboard.core.graph import Node, UIGraph
from flyboard.core.io import ScriptedIO
from flyboard.kernel import Kernel
from flyboard.platform.base import Platform
from flyboard.router import Proposal
from flyboard.dsl import Program, Step
from flyboard.speech import COMMAND, COMPOSE, CONTINUOUS, DICTATION, Utterance, format_dictation
from flyboard.speech.benchmark import (
    GPUMemory,
    _wait_for_cpp_port,
    cpp_server,
    measure,
    read_pcm,
    replay,
    word_errors,
    words,
)
from flyboard.speech.benchmark import main as benchmark_main
from flyboard.speech.capture import ContinuousCapture, LocalSpeech, Press, PushToTalk, Release
from flyboard.speech.engines import (
    FRAME_BYTES,
    SAMPLE_RATE,
    FasterWhisper,
    VoskSession,
    WhisperCpp,
)
from flyboard.speech.prepare_corpus import common_voice_clips

FIXTURES = Path(__file__).with_name("fixtures")
TRANSCRIPTS = {
    "fleurs-esqui.wav": "Pense na rota de esqui como uma rota de caminhada.",
    "fleurs-luna.wav": "Outros lutadores também prestaram homenagem a Luna.",
}


class FakeVAD:
    def is_speech(self, frame, sample_rate):
        assert sample_rate == SAMPLE_RATE
        return any(frame)


def test_continuous_capture_to_verified_action_latency(record_property):
    events = []
    capture = ContinuousCapture(FakeVAD(), events.append)
    voiced, quiet = b"\x00\x10" * (FRAME_BYTES // 2), bytes(FRAME_BYTES)
    ended_at = perf_counter()
    for _ in range(5):
        capture.audio(voiced, ended_at, 4)
    for i in range(15):
        capture.audio(quiet, ended_at + (i + 1) * .02, 4)
    utterance, = LocalSpeech(SimpleNamespace(transcribe=lambda pcm: "volume 35"),
                             events=events, vad=FakeVAD()).utterances()
    assert utterance.mode == CONTINUOUS and utterance.capture_generation == 4
    assert events[-1].at - utterance.speech_ended_at == pytest.approx(.3)

    from flyboard.core.system import SystemResult

    times = []

    def act(action):
        assert action.op.value == "volume" and action.value == 35
        times.append(perf_counter())
        return SystemResult.VERIFIED

    platform = SimpleNamespace(snapshot=lambda: UIGraph({}), system_action=act)
    kernel = Kernel(platform, ScriptedIO())
    assert kernel.handle(utterance).ok
    elapsed_ms = 300 + (times[0] - ended_at) * 1000
    record_property("simulated_end_of_speech_to_action_ms", elapsed_ms)
    print(f"Fake end-of-speech to action: {elapsed_ms:.1f} ms (300 ms virtual VAD tail)")


def test_continuous_capture_warns_once_for_near_silence():
    events = []
    capture = ContinuousCapture(FakeVAD(), events.append)
    quiet = bytes(FRAME_BYTES)
    assert [i for i in range(550) if capture.audio(quiet, i * .02, 0)] == [499]
    assert events == []


def test_continuous_unrecognized_or_incomplete_model_output_never_prompts():
    io = ScriptedIO()
    model = SimpleNamespace(name="L2", propose=lambda *_: Proposal(Program((Step("volume", text="35"),)), .1))
    platform = SimpleNamespace(snapshot=lambda: UIGraph({}), system_action=Mock())
    kernel = Kernel(platform, io, layers=[model])
    utterance = Utterance("conversa ambiente", CONTINUOUS)
    assert kernel.handle(utterance) is None
    model.propose = lambda *_: Proposal(Program((Step("volume", text="35"),)), .99, missing=("música",))
    assert kernel.handle(utterance) is None
    assert io.prompts == io.messages == []
    platform.system_action.assert_not_called()


@pytest.mark.parametrize("prefix", ["", "Flyboard, "])
def test_hands_free_edit_does_not_require_prefix_or_confirmation(prefix):
    io = ScriptedIO()
    field = Node("edit", "textbox", states=frozenset({"focused", "editable"}), value="")
    nodes = {field.id: field}
    platform = SimpleNamespace(snapshot=lambda: UIGraph(dict(nodes)),
                               insert_text=Mock(side_effect=lambda text: nodes.update(edit=replace(field, value=text))),
                               wait_settled=lambda *_: True)
    kernel = Kernel(platform, io)
    assert kernel.handle(Utterance(f"{prefix}type wanted text", CONTINUOUS)).ok
    platform.insert_text.assert_called_once_with("wanted text")
    assert not io.prompts


def test_hands_free_close_still_requires_confirmation():
    io = ScriptedIO()
    platform = SimpleNamespace(snapshot=lambda: UIGraph({}), system_action=Mock())
    kernel = Kernel(platform, io)
    assert kernel.handle(Utterance("feche a janela Relatório", CONTINUOUS)).reason == "declined"
    platform.system_action.assert_not_called()
    assert len(io.prompts) == 1


@pytest.mark.parametrize("shortcut", ["Alt+F4", "Ctrl+W", "Ctrl+Shift+W", "Shift+Control+W", "Ctrl+Q", "Ctrl+F4"])
def test_hands_free_close_shortcuts_require_confirmation(shortcut):
    io = ScriptedIO()
    platform = SimpleNamespace(snapshot=lambda: UIGraph({}), press=Mock())
    kernel = Kernel(platform, io)
    assert kernel.handle(Utterance(f"press {shortcut}", CONTINUOUS)).reason == "declined"
    platform.press.assert_not_called()
    assert len(io.prompts) == 1


def test_cuda_transcribe_error_retries_on_cpu_and_stays_there(monkeypatch):
    devices = []
    warnings = []

    class Model:
        def __init__(self, model, *, device, compute_type, **kwargs):
            devices.append((device, compute_type))
            self.device = device

        def transcribe(self, *args, **kwargs):
            def segments():
                if self.device == "cuda":
                    raise RuntimeError("Library cublas64_12.dll is not found")
                yield SimpleNamespace(text=" Olá")

            return segments(), None

    pytest.importorskip("numpy")
    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=Model))
    engine = FasterWhisper("small", device="cuda", on_cuda_fallback=warnings.append)
    assert engine.transcribe(b"\x00\x00") == "Olá"
    assert engine.transcribe(b"\x00\x00") == "Olá"
    assert devices == [("cuda", "int8_float16"), ("cpu", "int8")]
    assert len(warnings) == 1 and "cublas64_12.dll" in warnings[0]


def test_capture_continues_after_a_transcription_error():
    engine = Mock()
    engine.transcribe.side_effect = [RuntimeError("modelo indisponível"), "segundo áudio"]
    events = [Press(COMMAND), bytes([1]) * FRAME_BYTES, Release(perf_counter())] * 2
    speech = LocalSpeech(engine, events=events, vad=FakeVAD())
    warnings = []
    speech.on_error = warnings.append
    utterance, = speech.utterances()
    assert utterance.text == "segundo áudio"
    assert len(warnings) == 1 and "modelo indisponível" in warnings[0]


def test_app_ptt_modes_and_overlapping_presses(monkeypatch):
    monkeypatch.setattr("flyboard.speech.capture.perf_counter", Mock(side_effect=range(1, 10)))
    capture = PushToTalk()
    capture.audio(b"idle")
    capture.on_ptt(DICTATION, True)
    capture.on_ptt(COMMAND, True)
    capture.on_ptt(DICTATION, True)
    capture.audio(b"dictated")
    capture.on_ptt(COMMAND, False)
    capture.on_ptt(DICTATION, False)
    capture.on_ptt(COMMAND, True)
    capture.on_ptt(COMMAND, False)
    capture.on_ptt(COMPOSE, True)
    capture.on_ptt(COMPOSE, False)
    assert [capture.events.get_nowait() for _ in range(7)] == [
        Press(DICTATION), b"dictated", Release(5), Press(COMMAND), Release(7),
        Press(COMPOSE), Release(9),
    ]
    assert capture.events.empty()


def test_final_reuses_decode_when_only_digital_silence_was_added():
    voiced = b"\x01" * FRAME_BYTES
    events = [Press(DICTATION), voiced, bytes(FRAME_BYTES), Release(perf_counter())]
    engine = Mock()
    engine.transcribe.return_value = "Olá!"
    results = LocalSpeech(engine, events=events, vad=FakeVAD(), partial_ms=20).utterances()
    final, = [result for result in results if result.final]
    assert final.text == "Olá!"
    engine.transcribe.assert_called_once_with(voiced)


def test_vad_skips_silence_and_keeps_only_padded_speech():
    silence, voice = bytes(FRAME_BYTES), b"\x01" * FRAME_BYTES
    engine = Mock()
    engine.transcribe.return_value = "Olá!"
    events = [
        Press(COMMAND), silence, Release(perf_counter()),
        Press(DICTATION), *([silence] * 20), voice, *([silence] * 20), Release(perf_counter()),
    ]
    utterance, = LocalSpeech(engine, events=events, vad=FakeVAD()).utterances()
    engine.transcribe.assert_called_once_with(silence * 12 + voice + silence * 12)
    assert (utterance.text, utterance.mode, utterance.audio_ms, utterance.final) == (
        "Olá!", DICTATION, 820, True,
    )


def test_partial_does_not_replace_final_with_new_audio():
    voiced = b"\x01" * FRAME_BYTES
    decoded = Event()

    def transcribe(pcm):
        if len(pcm) == FRAME_BYTES:
            decoded.set()
            return "João"
        return "João chegará."

    def events():
        yield Press(COMMAND)
        yield voiced
        assert decoded.wait(2)
        deadline = perf_counter() + 2
        while not saw_partial.is_set():
            assert perf_counter() < deadline
            sleep(0.001)
            yield voiced
        yield Release(perf_counter())

    engine = Mock()
    engine.transcribe.side_effect = transcribe
    saw_partial = Event()
    utterances = LocalSpeech(engine, events=events(), vad=FakeVAD(), partial_ms=20).utterances()
    partial = next(utterances)
    saw_partial.set()
    final, = utterances
    assert [(result.text, result.final) for result in (partial, final)] == [
        ("João", False), ("João chegará.", True),
    ]


@pytest.mark.parametrize("mode", [DICTATION, COMMAND, COMPOSE])
def test_only_dictation_opts_in_to_punctuation(mode):
    phrase = "Olá vírgula João nova linha AÇÃO 😀"
    assert format_dictation(phrase) == phrase
    engine = Mock()
    engine.transcribe.return_value = phrase
    events = [Press(mode), b"\x01" * FRAME_BYTES, Release(perf_counter())]
    utterance, = LocalSpeech(
        engine, events=events, vad=FakeVAD(), spoken_punctuation=True,
    ).utterances()
    assert utterance.text == ("Olá, João\nAÇÃO 😀" if mode == DICTATION else phrase)


def test_default_dictation_strips_edge_whitespace():
    assert format_dictation("\nOlá nova linha\n") == "Olá nova linha"


@pytest.mark.parametrize(("transcript", "expected"), [
    (" nova linha Olá ", "\nOlá"),
    (" Olá nova linha. ", "Olá\n"),
    (" nova linha ", "\n"),
    ("nova linha nova linha", "\n\n"),
    ("Olá\nnova linha", "Olá\n\n"),
])
def test_spoken_line_breaks_survive_final_dictation(transcript, expected):
    engine = Mock()
    engine.transcribe.return_value = transcript
    events = [Press(DICTATION), b"\x01" * FRAME_BYTES, Release(perf_counter())]
    final, = LocalSpeech(
        engine, events=events, vad=FakeVAD(), spoken_punctuation=True,
    ).utterances()
    assert final.final and final.text == expected

    field = Node("text", "textbox", value="", states=frozenset({"focused", "editable", "multiline"}))
    platform = Mock(spec=Platform)
    platform.snapshot.return_value = UIGraph({field.id: field})

    def insert(text):
        platform.snapshot.return_value = UIGraph({field.id: replace(field, value=text)})

    platform.insert_text.side_effect = insert
    assert Kernel(platform, ScriptedIO()).handle(final).ok
    platform.insert_text.assert_called_once_with(expected)


def test_dictation_never_routes_or_acts_on_a_partial():
    text = "Clique em Enviar — João, 東京 😀"
    field = Node("text", "textbox", value="", states=frozenset({"focused", "editable"}))
    platform = Mock(spec=Platform)
    platform.snapshot.side_effect = lambda: UIGraph({field.id: field})

    def insert(value):
        nonlocal field
        field = replace(field, value=field.value + value)

    platform.insert_text.side_effect = insert
    kernel = Kernel(platform, ScriptedIO())
    kernel.router.route = Mock(side_effect=AssertionError("dictation called the router"))
    pcm = read_pcm(FIXTURES / "fleurs-luna.wav")
    engine = Mock()
    engine.transcribe.return_value = text
    final, = LocalSpeech(engine, events=replay(pcm), vad=FakeVAD(), partial_ms=5001).utterances()
    assert kernel.handle(replace(final, final=False)) is None
    platform.insert_text.assert_not_called()
    assert kernel.handle(final).ok
    platform.insert_text.assert_called_once_with(text)
    kernel.router.route.assert_not_called()


def test_wer_keeps_accents_and_number_rendering():
    assert words("AÇÂO, 12! João") == ["açâo", "12", "joão"]
    assert word_errors(words("Avó vinte"), words("Avo 20")) == 2
    assert word_errors(words("um dois três"), words("um três quatro")) == 2


def test_cpp_request_bounds_audio_context_and_disables_fallback(monkeypatch):
    engine = WhisperCpp()
    request = Mock(wraps=lambda request, timeout: io.BytesIO(b'{"text":" resultado "}'))
    monkeypatch.setattr(engine._http, "open", request)
    assert engine.transcribe(b"\x00" * FRAME_BYTES * 250) == "resultado"
    body = request.call_args.args[0].data
    for key, value in {
        "language": "pt", "temperature": "0", "temperature_inc": "0", "no_context": "true",
        "no_timestamps": "true", "suppress_nst": "true", "audio_ctx": "512",
    }.items():
        assert f'name="{key}"\r\n\r\n{value}\r\n'.encode() in body


def test_cpp_full_audio_context_overrides_server_default(monkeypatch):
    engine = WhisperCpp(full_audio_ctx=True)
    request = Mock(side_effect=lambda *args, **kwargs: io.BytesIO(b'{"text":" resultado "}'))
    monkeypatch.setattr(engine._http, "open", request)
    assert engine.transcribe(b"\x00" * FRAME_BYTES) == "resultado"
    assert b'name="audio_ctx"\r\n\r\n0\r\n' in request.call_args.args[0].data


def test_cpp_port_waits_for_listening_server_to_stop(monkeypatch):
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        port = server.getsockname()[1]
        pause = Mock(side_effect=lambda seconds: server.close())
        monkeypatch.setattr("flyboard.speech.benchmark.sleep", pause)
        assert _wait_for_cpp_port(port) == port
        pause.assert_called_once()


def test_cpp_port_reports_busy_port_and_alternative():
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        port = server.getsockname()[1]
        with pytest.raises(RuntimeError, match=rf"{port} is busy; .*--cpp-port 0"):
            _wait_for_cpp_port(port, timeout=0)
        selected = _wait_for_cpp_port(0)
        assert selected > 0 and selected != port


def test_cpp_default_port_falls_back_when_busy(monkeypatch, capsys):
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        port = server.getsockname()[1]
        monkeypatch.setattr("flyboard.speech.benchmark.WHISPER_CPP_PORT", port)
        selected = _wait_for_cpp_port(timeout=0)
        assert selected > 0 and selected != port
        assert f"port 127.0.0.1:{port} is busy; using 127.0.0.1:{selected}" in capsys.readouterr().err


def test_vosk_session_keeps_endpointed_segments_and_live_hypotheses():
    recognizer = Mock()
    recognizer.AcceptWaveform.side_effect = [True, False]
    recognizer.Result.return_value = '{"text": "olá"}'
    recognizer.PartialResult.return_value = '{"partial": "bom"}'
    recognizer.FinalResult.return_value = '{"text": "bom dia"}'
    session = VoskSession(recognizer)
    session.feed(b"first")
    session.feed(b"second")
    assert session.partial() == "olá bom"
    assert session.finish() == "olá bom dia"


def test_vosk_partial_can_return_a_closed_segment():
    recognizer = Mock()
    recognizer.AcceptWaveform.side_effect = [False, False]
    recognizer.PartialResult.side_effect = [
        '{"text": ""}', '{"text": "olá"}', '{"text": "olá"}', '{"partial": "bom"}',
    ]
    recognizer.FinalResult.return_value = '{"text": "bom dia"}'
    session = VoskSession(recognizer)
    session.feed(b"first")
    assert session.partial() == ""
    assert session.partial() == session.partial() == "olá"
    session.feed(b"second")
    assert session.partial() == "olá bom"
    assert session.finish() == "olá bom dia"


def test_read_corpus_rejects_unpinned_source(tmp_path, monkeypatch):
    source = tmp_path / "test.parquet"
    source.write_bytes(b"wrong source")
    parquet = Mock()
    monkeypatch.setitem(sys.modules, "pyarrow", SimpleNamespace(parquet=parquet))
    monkeypatch.setitem(sys.modules, "pyarrow.parquet", parquet)
    with pytest.raises(ValueError, match="wrong SHA-256"):
        list(common_voice_clips(source, []))
    parquet.ParquetFile.assert_not_called()


def test_benchmark_reports_p95_details_and_counts_missing_in_wer(monkeypatch):
    hypotheses = iter([
        [Utterance("casa", final=False), Utterance("casa", stt_ms=10)],
        [Utterance("casa", stt_ms=100)],
        [],
    ])
    monkeypatch.setattr(
        "flyboard.speech.benchmark.LocalSpeech",
        lambda *args, **kwargs: SimpleNamespace(utterances=lambda: iter(next(hypotheses))),
    )
    row = {"wav": "fleurs-esqui.wav", "text": "casa"}
    result = measure(Mock(), [row] * 3, FIXTURES, realtime=False, details=True)
    assert result["release_to_final_p50_ms"] == 55
    assert result["release_to_final_p95_ms"] == 100
    assert result["partials"] == result["no_final"] == result["word_errors"] == 1
    assert result["wer_percent"] == pytest.approx(100 / 3)
    assert result["samples"][-1] == {
        "wav": row["wav"], "reference": "casa", "hypothesis": "", "word_errors": 1, "stt_ms": None,
    }


def test_benchmark_selects_faster_whisper_cuda_compute_type(monkeypatch, tmp_path, capsys):
    (tmp_path / "manifest.tsv").write_text("wav\ttext\n" + "clip.wav\tolá\n" * 50, encoding="utf-8")
    engine = Mock()
    monkeypatch.setattr("flyboard.speech.benchmark.FasterWhisper", engine)
    monkeypatch.setattr("flyboard.speech.benchmark.measure", Mock(return_value={}))
    model = tmp_path / "turbo"
    monkeypatch.setattr(sys, "argv", [
        "benchmark", str(tmp_path), "--model", str(model), "--device", "cuda", "--compute-type", "float16",
    ])
    benchmark_main()
    engine.assert_called_once_with(model, device="cuda", threads=4, compute_type="float16")
    assert '"compute_type": "float16"' in capsys.readouterr().out


@pytest.mark.parametrize(("baseline", "peak", "requires_cpu"), [
    (2560, 3584, False),
    (3000, 3585, True),
    (1500, 2525, True),
])
def test_vram_report_checks_stt_and_total_limits(monkeypatch, baseline, peak, requires_cpu):
    monkeypatch.setattr(GPUMemory, "_read", lambda self: baseline)
    gpu = GPUMemory(0)
    gpu.peak = peak
    assert gpu.report() == {
        "vram_baseline_mib": baseline,
        "vram_total_peak_mib": peak,
        "vram_delta_peak_mib": peak - baseline,
        "stt_requires_cpu": requires_cpu,
    }


@pytest.mark.slow
def test_fixed_wav_transcribes_expected_text():
    model_path = os.getenv("FLYBOARD_TEST_TURBO")
    if not model_path:
        pytest.skip("Set FLYBOARD_TEST_TURBO to the local faster-whisper turbo model")
    engine = FasterWhisper(model_path)
    for name, expected in TRANSCRIPTS.items():
        speech = LocalSpeech(engine, events=replay(read_pcm(FIXTURES / name)), partial_ms=5001)
        final, = speech.utterances()
        assert final.text == expected


@pytest.mark.slow
def test_target_latency():
    corpus, model = os.getenv("FLYBOARD_B2_CORPUS"), os.getenv("FLYBOARD_B2_MODEL")
    if not corpus or not model:
        pytest.skip("Set FLYBOARD_B2_CORPUS and FLYBOARD_B2_MODEL on the target PC")
    directory = Path(corpus)
    with (directory / "manifest.tsv").open(encoding="utf-8", newline="") as file:
        rows = list(csv.DictReader(file, delimiter="\t"))
    assert len(rows) == 50
    device = os.getenv("FLYBOARD_B2_DEVICE", "cpu")
    server = os.getenv("FLYBOARD_B2_CPP_SERVER")
    if server:
        with cpp_server(Path(server), Path(model), device, 4, 0) as engine:
            result = measure(engine, rows, directory, realtime=True)
    else:
        result = measure(FasterWhisper(model, device=device), rows, directory, realtime=True)
    assert not result["no_final"], result
    assert result["release_to_final_p50_ms"] <= 250, result
