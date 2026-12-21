"""Print local hypotheses from a mono 16 kHz PCM16 WAV without executing desktop actions."""
from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from pathlib import Path

from flyboard.config import WHISPER_CPP_PORT
from flyboard.speech.benchmark import read_pcm, replay
from flyboard.speech.capture import LocalSpeech
from flyboard.speech.engines import FasterWhisper, WhisperCpp


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wav", type=Path)
    engines = parser.add_mutually_exclusive_group(required=True)
    engines.add_argument("--model", help="Local faster-whisper model directory")
    engines.add_argument(
        "--cpp-port", type=int, nargs="?", const=WHISPER_CPP_PORT,
        help=f"Use local whisper-server (default port: {WHISPER_CPP_PORT})",
    )
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cpu")
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--spoken-punctuation", action="store_true")
    args = parser.parse_args()
    engine = (
        FasterWhisper(args.model, device=args.device, threads=args.threads)
        if args.model else WhisperCpp(args.cpp_port)
    )
    speech = LocalSpeech(
        engine, events=replay(read_pcm(args.wav), realtime=True),
        spoken_punctuation=args.spoken_punctuation,
    )
    try:
        for utterance in speech.utterances():
            print(json.dumps(asdict(utterance), ensure_ascii=False), flush=True)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
