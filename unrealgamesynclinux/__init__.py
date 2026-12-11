"""Independent desktop frontend; Epic's UGS remains the sync engine."""

from pathlib import Path

APP_NAME = "UnrealGameSyncLinux"
APP_COMMAND = "unrealgamesynclinux"
APP_ICON = Path(__file__).with_name("ugs.svg")
__version__ = "1.1.11"


def desktop_quote(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("`", "\\`").replace("$", "\\$").replace("%", "%%")
    return f'"{escaped}"'
