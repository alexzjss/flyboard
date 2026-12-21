"""Print local push-to-talk hypotheses without executing desktop actions."""
from __future__ import annotations

import argparse
import json
from dataclasses import asdict

from flyboard.speech.capture import LocalSpeech
from flyboard.speech.engines import FasterWhisper, WhisperCpp


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    engines = parser.add_mutually_exclusive_group(required=True)
    engines.add_argument("--model", help="Local faster-whisper model directory")
    engines.add_argument("--cpp-port", type=int, help="Local whisper-server port")
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cpu")
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--spoken-punctuation", action="store_true")
    args = parser.parse_args()
    engine = (
        FasterWhisper(args.model, device=args.device, threads=args.threads)
        if args.model else WhisperCpp(args.cpp_port)
    )
    speech = LocalSpeech(engine, spoken_punctuation=args.spoken_punctuation)
    try:
        for utterance in speech.utterances():
            print(json.dumps(asdict(utterance), ensure_ascii=False), flush=True)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
