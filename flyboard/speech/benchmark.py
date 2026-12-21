"""Measure PT-BR WER and key-release to final latency on a fixed WAV corpus."""
from __future__ import annotations

import argparse
import csv
import errno
import json
import platform
import re
import socket
import subprocess
import sys
import threading
import unicodedata
import wave
from collections.abc import Iterator
from contextlib import contextmanager
from math import ceil
from pathlib import Path
from statistics import median
from time import perf_counter, sleep

from flyboard.config import WHISPER_CPP_PORT
from flyboard.speech import DICTATION, Utterance, format_dictation
from flyboard.speech.capture import CaptureEvent, LocalSpeech, Press, Release
from flyboard.speech.engines import (
    FRAME_BYTES,
    FRAME_MS,
    SAMPLE_RATE,
    FasterWhisper,
    Vosk,
    WhisperCpp,
)


def read_pcm(path: Path) -> bytes:
    with wave.open(str(path), "rb") as wav:
        if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, SAMPLE_RATE):
            raise ValueError(f"{path}: expected mono PCM16 at 16 kHz")
        return wav.readframes(wav.getnframes())


def replay(pcm: bytes, *, realtime: bool = False) -> Iterator[CaptureEvent]:
    yield Press(DICTATION)
    start = perf_counter()
    for index, offset in enumerate(range(0, len(pcm), FRAME_BYTES), 1):
        if realtime:
            remaining = start + index * FRAME_MS / 1000 - perf_counter()
            if remaining > 0:
                sleep(remaining)
        yield pcm[offset:offset + FRAME_BYTES].ljust(FRAME_BYTES, b"\x00")
    yield Release(perf_counter())


def words(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", unicodedata.normalize("NFC", text).casefold())


def word_errors(reference: list[str], hypothesis: list[str]) -> int:
    row = list(range(len(hypothesis) + 1))
    for i, expected in enumerate(reference, 1):
        next_row = [i]
        for j, actual in enumerate(hypothesis, 1):
            next_row.append(min(next_row[-1] + 1, row[j] + 1, row[j - 1] + (expected != actual)))
        row = next_row
    return row[-1]


class GPUMemory:
    def __init__(self, gpu_index: int) -> None:
        self.command = [
            "nvidia-smi", "-i", str(gpu_index), "--query-gpu=memory.used",
            "--format=csv,noheader,nounits",
        ]
        self.baseline = self.peak = self._read()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._sample)

    def _read(self) -> int:
        return int(subprocess.check_output(self.command, text=True, timeout=5).strip())

    def report(self) -> dict[str, int | bool]:
        delta = self.peak - self.baseline
        return {
            "vram_baseline_mib": self.baseline,
            "vram_total_peak_mib": self.peak,
            "vram_delta_peak_mib": delta,
            "stt_requires_cpu": delta > 1024 or self.peak > 3584,
        }

    def _sample(self) -> None:
        try:
            while not self._stop.is_set():
                self.peak = max(self.peak, self._read())
                self._stop.wait(0.2)
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            self.error = error

    def __enter__(self):
        self.error = None
        self._thread.start()
        return self

    def __exit__(self, *exc_info):
        self._stop.set()
        self._thread.join()
        if self.error is not None and exc_info[0] is None:
            raise RuntimeError("GPU sampling failed") from self.error


def _wait_for_cpp_port(port: int | None = None, *, timeout: float = 5.0) -> int:
    prefer_default = port is None
    if port is None:
        port = WHISPER_CPP_PORT
    deadline = perf_counter() + timeout
    busy_errors = {errno.EADDRINUSE}
    if sys.platform == "win32":
        busy_errors.update((errno.EACCES, errno.WSAEADDRINUSE, errno.WSAEACCES))
    while True:
        try:
            with socket.socket() as probe:
                if sys.platform != "win32":
                    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                probe.bind(("127.0.0.1", port))
                probe.listen(1)
                return probe.getsockname()[1]
        except OSError as error:
            if port == 0 or (error.errno not in busy_errors and getattr(error, "winerror", None) not in busy_errors):
                raise
            remaining = deadline - perf_counter()
            if remaining <= 0:
                message = (
                    f"whisper-server port 127.0.0.1:{port} is busy; "
                )
                if prefer_default:
                    free_port = _wait_for_cpp_port(0)
                    print(f"{message}using 127.0.0.1:{free_port}", file=sys.stderr)
                    return free_port
                raise RuntimeError(message + "stop the other server or pass --cpp-port 0") from error
            sleep(min(0.1, remaining))


@contextmanager
def cpp_server(
    binary: Path, model: Path, device: str, threads: int, port: int | None = None, *,
    full_audio_ctx: bool = False,
):
    port = _wait_for_cpp_port(port)
    command = [
        str(binary.resolve()), "-m", str(model.resolve()), "-t", str(threads),
        "--host", "127.0.0.1", "--port", str(port), "-l", "pt",
    ]
    if device == "cpu":
        command.append("--no-gpu")
    process = subprocess.Popen(command, cwd=binary.resolve().parent, stdout=subprocess.DEVNULL)
    try:
        deadline = perf_counter() + 60
        while process.poll() is None and perf_counter() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                    break
            except OSError:
                sleep(0.1)
        else:
            raise RuntimeError("whisper-server did not start")
        yield WhisperCpp(port, full_audio_ctx=full_audio_ctx)
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=10)


def replay_vosk(engine: Vosk, pcm: bytes) -> Iterator[Utterance]:
    import webrtcvad

    session = engine.start()
    vad = webrtcvad.Vad(2)
    voiced = False
    previous = ""
    start = perf_counter()
    for index, offset in enumerate(range(0, len(pcm), FRAME_BYTES), 1):
        release_at = start + index * FRAME_MS / 1000
        remaining = release_at - perf_counter()
        if remaining > 0:
            sleep(remaining)
        frame = pcm[offset:offset + FRAME_BYTES].ljust(FRAME_BYTES, b"\x00")
        voiced |= vad.is_speech(frame, SAMPLE_RATE)
        session.feed(frame)
        if voiced and index % (1200 // FRAME_MS) == 0:
            text = session.partial()
            if text and text != previous:
                yield Utterance(text, DICTATION, final=False)
                previous = text
    final = format_dictation(session.finish())
    if voiced and final:
        yield Utterance(final, DICTATION, stt_ms=(perf_counter() - release_at) * 1000)


def measure(engine, rows, directory: Path, realtime: bool, *, details: bool = False) -> dict:
    engine.transcribe(read_pcm(directory / rows[0]["wav"]))
    latencies = []
    errors = total_words = partials = missing = 0
    samples = []
    for row in rows:
        pcm = read_pcm(directory / row["wav"])
        if not pcm or len(pcm) > SAMPLE_RATE * 2 * 5:
            raise ValueError(f"{row['wav']}: expected between 0 and 5 seconds")
        if realtime and isinstance(engine, Vosk):
            utterances = replay_vosk(engine, pcm)
        else:
            speech = LocalSpeech(
                engine, events=replay(pcm, realtime=realtime), partial_ms=1200 if realtime else 5001,
            )
            utterances = speech.utterances()
        final = None
        for result in utterances:
            if result.final:
                final = result
            else:
                partials += 1
        reference = words(row["text"])
        hypothesis = final.text if final else ""
        edits = word_errors(reference, words(hypothesis))
        errors += edits
        total_words += len(reference)
        if final:
            latencies.append(final.stt_ms)
        else:
            missing += 1
        if details:
            samples.append({
                "wav": row["wav"], "reference": row["text"], "hypothesis": hypothesis,
                "word_errors": edits, "stt_ms": round(final.stt_ms, 2) if final else None,
            })
    return {
        "clips": len(rows), "no_final": missing, "partials": partials,
        "reference_words": total_words, "word_errors": errors, "wer_percent": 100 * errors / total_words,
        "release_to_final_p50_ms": round(median(latencies), 2) if latencies else None,
        "release_to_final_p95_ms": (
            round(sorted(latencies)[ceil(0.95 * len(latencies)) - 1], 2) if latencies else None
        ),
        **({"samples": samples} if details else {}),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("corpus", type=Path, help="Directory containing manifest.tsv and WAVs")
    parser.add_argument("--model", type=Path, required=True)
    engines = parser.add_mutually_exclusive_group()
    engines.add_argument("--cpp-server", type=Path)
    engines.add_argument("--vosk", action="store_true", help="Use a local Vosk model (CPU only)")
    parser.add_argument(
        "--cpp-port", "--port", dest="port", type=int,
        help=f"whisper-server port (prefers {WHISPER_CPP_PORT} by default; 0 selects a free port)",
    )
    parser.add_argument(
        "--full-audio-ctx", action="store_true", help="Use the full whisper.cpp encoder context",
    )
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cpu")
    parser.add_argument(
        "--compute-type", choices=("int8_float16", "float16"),
        help="CUDA faster-whisper precision (default: int8_float16)",
    )
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--realtime", action="store_true")
    parser.add_argument("--gpu-index", type=int, help="Sample device VRAM via nvidia-smi")
    parser.add_argument("--details", action="store_true", help="Include per-clip hypotheses and timings")
    args = parser.parse_args()
    if args.full_audio_ctx and not args.cpp_server:
        parser.error("--full-audio-ctx requires --cpp-server")
    if args.vosk and args.device != "cpu":
        parser.error("Vosk is CPU only")
    if args.compute_type and (args.device != "cuda" or args.cpp_server or args.vosk):
        parser.error("--compute-type is only for faster-whisper on CUDA")
    compute_type = None
    if not (args.cpp_server or args.vosk):
        compute_type = args.compute_type or ("int8" if args.device == "cpu" else "int8_float16")
    with (args.corpus / "manifest.tsv").open(encoding="utf-8", newline="") as file:
        rows = list(csv.DictReader(file, delimiter="\t"))
    if len(rows) != 50:
        parser.error("expected 50 fixed corpus rows")

    @contextmanager
    def engine():
        if args.cpp_server:
            with cpp_server(
                args.cpp_server, args.model, args.device, args.threads, args.port,
                full_audio_ctx=args.full_audio_ctx,
            ) as cpp:
                yield cpp
        elif args.vosk:
            yield Vosk(args.model)
        else:
            yield FasterWhisper(
                args.model, device=args.device, threads=args.threads, compute_type=compute_type,
            )

    def run():
        with engine() as stt:
            return measure(stt, rows, args.corpus, args.realtime, details=args.details)

    vram = {}
    if args.gpu_index is None:
        results = run()
    else:
        with GPUMemory(args.gpu_index) as gpu:
            results = run()
        vram = gpu.report()
    print(json.dumps({
        "platform": platform.platform(),
        "engine": "whisper.cpp" if args.cpp_server else "vosk" if args.vosk else "faster-whisper",
        "corpus": args.corpus.name,
        "model": args.model.name, "device": args.device, "threads": args.threads,
        **({"compute_type": compute_type} if compute_type else {}),
        **({"audio_ctx": "full" if args.full_audio_ctx else "reduced"} if args.cpp_server else {}),
        "replay": (
            "realtime WAV (native Vosk stream)" if args.vosk and args.realtime
            else "realtime WAV with partials" if args.realtime
            else "burst WAV without partials"
        ),
        **results, **vram,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
