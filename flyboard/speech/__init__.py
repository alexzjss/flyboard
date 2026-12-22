"""Speech contracts and dictation formatting."""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Protocol

DICTATION, COMMAND, COMPOSE = "dictation", "command", "compose"
CONTINUOUS = "continuous"


@dataclass(frozen=True)
class Utterance:
    """One finished stretch of speech. `mode` comes from which push-to-talk key was held."""
    text: str
    mode: str = COMMAND
    lang: str = "pt"
    final: bool = True       # False: a partial hypothesis, usable only for pre-warming
    audio_ms: float = 0.0    # duration of the audio
    stt_ms: float = 0.0      # key release -> final text
    spoken_punctuation: bool = False
    capture_generation: int | None = None
    speech_ended_at: float | None = None


class SpeechSource(Protocol):
    def utterances(self) -> Iterator[Utterance]:
        """Blocks; yields partial hypotheses (final=False) and then the final one per utterance."""
        ...


class ScriptedSpeech:
    def __init__(self, items: list[Utterance]) -> None:
        self.items = items

    def utterances(self) -> Iterator[Utterance]:
        yield from self.items


_SPOKEN_PUNCTUATION = re.compile(
    r"[ \t]*\b(vírgula|nova linha)\b[,.]?[ \t]*", re.IGNORECASE
)


def format_dictation(text: str, *, spoken_punctuation: bool = False) -> str:
    """Normalize dictation, optionally interpreting spoken punctuation."""
    text = unicodedata.normalize("NFC", text)
    if not spoken_punctuation:
        return text.strip()
    text = _SPOKEN_PUNCTUATION.sub(
        lambda match: ", " if match[1].lower() == "vírgula" else "\n",
        text,
    )
    return text.strip(" \t")
