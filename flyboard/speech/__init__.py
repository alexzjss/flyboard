"""Speech contracts. Engines (STT, VAD, push-to-talk capture) are ticket B2."""
from __future__ import annotations

import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Protocol

DICTATION, COMMAND, COMPOSE = "dictation", "command", "compose"


@dataclass(frozen=True)
class Utterance:
    """One finished stretch of speech. `mode` comes from which push-to-talk key was held."""
    text: str
    mode: str = COMMAND
    lang: str = "pt"
    final: bool = True       # False: a partial hypothesis, usable only for pre-warming
    audio_ms: float = 0.0    # duration of the audio
    stt_ms: float = 0.0      # key release -> final text


class SpeechSource(Protocol):
    def utterances(self) -> Iterator[Utterance]:
        """Blocks; yields partial hypotheses (final=False) and then the final one per utterance."""
        ...


class ScriptedSpeech:
    def __init__(self, items: list[Utterance]) -> None:
        self.items = items

    def utterances(self) -> Iterator[Utterance]:
        yield from self.items


def format_dictation(text: str) -> str:
    """What gets inserted for dictation: the transcript itself, NFC-normalised, edges trimmed.

    Deliberately no rewriting; spoken-punctuation commands are an opt-in formatter in ticket B2.
    """
    return unicodedata.normalize("NFC", text).strip()
