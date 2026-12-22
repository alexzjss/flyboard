"""The one table of keys and ports (docs/PLAN.md, ticket B6). No other module defines its own."""
from __future__ import annotations

from flyboard.speech import COMMAND, COMPOSE, DICTATION

# Single keys only: Ctrl+Alt is AltGr on Windows (types characters on ABNT2) and
# Ctrl+Shift+Esc opens Task Manager. Hooks swallow these keys.
PUSH_TO_TALK = {"f8": DICTATION, "f9": COMMAND, "f10": COMPOSE}
CONFIRM_YES, CONFIRM_NO, STOP = "f6", "f7", "pause"
MUTE_LISTENING = "f11"

HOST = "127.0.0.1"
LLAMA_PORT, WHISPER_PORT = 8091, 8092
VISION_PORT = 8093
LLAMA_URL = f"http://{HOST}:{LLAMA_PORT}"

# Aliases read by the speech package (ticket B2).
SPEECH_HOTKEYS = {mode: key for key, mode in PUSH_TO_TALK.items()}
WHISPER_CPP_PORT = WHISPER_PORT
