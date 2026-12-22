"""Typed requests for deterministic desktop actions."""
from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum


class SystemOp(str, Enum):
    VOLUME = "volume"
    MEDIA = "media"
    OPEN_APP = "open_app"
    FOCUS_APP = "focus_app"
    SEARCH = "search"
    SEARCH_EXPLORER = "search_explorer"
    SEARCH_BROWSER = "search_browser"
    SEARCH_START = "search_start"
    SETTINGS = "settings"
    WIFI = "wifi"
    WIFI_CONNECT = "wifi_connect"
    AIRPLANE = "airplane"
    SWITCH_TAB = "switch_tab"
    CLOSE_TAB = "close_tab"
    CYCLE_TAB = "cycle_tab"
    SWITCH_WINDOW = "switch_window"
    CLOSE_WINDOW = "close_window"
    OPEN_SITE = "open_site"
    APP_SEARCH = "app_search"


SYSTEM_OPS = frozenset(op.value for op in SystemOp)
APPS = {
    "edge": "msedge.exe", "chrome": "chrome.exe", "firefox": "firefox.exe", "brave": "brave.exe",
    "spotify": "spotify.exe", "explorer": "explorer.exe", "notepad": "notepad.exe", "zen": "zen.exe",
    "claude": "claude.exe", "discord": "discord.exe", "vscode": "code.exe",
}
APP_ALIASES = {
    "edge": ("Edge", "Microsoft Edge"), "chrome": ("Chrome", "Google Chrome"),
    "firefox": ("Firefox", "Mozilla Firefox"), "brave": ("Brave", "Brave Browser"),
    "zen": ("Zen", "Zen Browser"), "spotify": ("Spotify",),
    "explorer": ("Explorador", "Explorador de Arquivos", "File Explorer", "Explorer"),
    "notepad": ("Bloco de Notas", "Notepad"),
    "claude": ("Claude",), "discord": ("Discord",), "vscode": ("VS Code", "Visual Studio Code"),
}
SITE_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,62}", re.IGNORECASE)
SETTINGS_PAGES = {
    "wifi": ("network-wifi", ("Wi-Fi",)),
    "airplane": ("network-airplanemode", ("Modo avião", "Airplane mode")),
    "sound": ("sound", ("Som", "Sound")),
    "display": ("display", ("Tela", "Ecrã", "Display")),
    "bluetooth": ("bluetooth", ("Bluetooth e dispositivos", "Bluetooth & devices",
                               "Bluetooth e outros dispositivos", "Bluetooth & other devices")),
}


def needs_confirmation(op: str, value: str) -> bool:
    return op in {"wifi_connect", "airplane", "close_window", "close_tab"} or (op == "wifi" and value != "on")


class SystemResult(Enum):
    VERIFIED = "verified"
    UNVERIFIED = "unverified"
    UNAVAILABLE = "unavailable"


class SystemAmbiguous(Exception):
    def __init__(self, choices: tuple[str, ...]) -> None:
        self.choices = choices
        super().__init__(", ".join(choices))


@dataclass(frozen=True)
class SystemAction:
    op: SystemOp
    value: int | str

    @classmethod
    def parse(cls, op: str, value: str) -> SystemAction:
        kind = SystemOp(op)
        if kind is SystemOp.VOLUME:
            if re.fullmatch(r"[0-9]{1,3}", value) and int(value) <= 100:
                return cls(kind, int(value))
            if value in {"mute", "unmute"}:
                return cls(kind, value)
        if kind is SystemOp.MEDIA and value in {"play_pause", "play", "pause", "next", "previous"}:
            return cls(kind, value)
        if kind in {SystemOp.OPEN_APP, SystemOp.FOCUS_APP} and value in APPS:
            return cls(kind, value)
        if kind in {SystemOp.SEARCH, SystemOp.SEARCH_EXPLORER, SystemOp.SEARCH_BROWSER, SystemOp.SEARCH_START} \
                and 0 < len(value.strip()) <= 160 and value.isprintable():
            return cls(kind, value.strip())
        if kind in {SystemOp.SWITCH_TAB, SystemOp.CLOSE_TAB, SystemOp.SWITCH_WINDOW, SystemOp.CLOSE_WINDOW,
                    SystemOp.APP_SEARCH}:
            if 0 < len(value.strip()) <= 160 and value.isprintable():
                return cls(kind, value.strip())
        if kind is SystemOp.CYCLE_TAB and value in {"next", "previous"}:
            return cls(kind, value)
        if kind is SystemOp.OPEN_SITE and len(value) <= 253 and SITE_HOST.fullmatch(value):
            return cls(kind, value.lower())
        if kind is SystemOp.SETTINGS and value in SETTINGS_PAGES:
            return cls(kind, value)
        if kind in {SystemOp.WIFI, SystemOp.AIRPLANE} and value in {"on", "off"}:
            return cls(kind, value)
        if kind is SystemOp.WIFI_CONNECT and 0 < len(value.strip()) <= 128 and value.isprintable() and '"' not in value:
            return cls(kind, value.strip())
        raise ValueError(f"invalid {op} argument")
