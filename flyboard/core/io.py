"""How the runtime talks to the human. The shell (HUD/overlay/voice) implements this."""
from __future__ import annotations

from typing import Protocol


class UserIO(Protocol):
    def confirm(self, prompt: str) -> bool:
        """Blocking yes/no. Must be answered by physical input, never by synthesized input."""
        ...

    def notify(self, message: str) -> None: ...


class ScriptedIO:
    """Test double: answers confirmations from a list (default: decline) and records everything."""

    def __init__(self, answers: list[bool] | None = None) -> None:
        self.answers = list(answers or [])
        self.prompts: list[str] = []
        self.messages: list[str] = []

    def confirm(self, prompt: str) -> bool:
        self.prompts.append(prompt)
        return self.answers.pop(0) if self.answers else False

    def notify(self, message: str) -> None:
        self.messages.append(message)


class ConsoleIO:
    def confirm(self, prompt: str) -> bool:
        return input(f"{prompt} [s/N] ").strip().lower() in {"s", "sim", "y", "yes"}

    def notify(self, message: str) -> None:
        print(message)
