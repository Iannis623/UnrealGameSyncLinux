"""Desktop preferences are separate from the authoritative Epic .ugs state."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
import json
import os
from pathlib import Path
import tempfile
import uuid

from .bridge_client import default_bridge


@dataclass
class DesktopProfile:
    name: str = "My project"
    directory: str = ""
    is_open: bool = True
    recent: bool = True
    server: str = ""
    user: str = ""
    client: str = ""
    client_project: str = ""
    api_url: str = ""
    horde_url: str = ""
    configuration: str = "DebugGame"
    editor_arguments: list[str] = field(default_factory=list)
    build_after: bool = False
    run_after: bool = False
    ide_after: bool = False
    binaries: bool = False
    archive_channels: list[str] = field(default_factory=list)
    generate_project_files: bool = True
    scheduled: bool = False
    schedule_time: str = "06:00"
    schedule_days: list[int] = field(default_factory=lambda: [0, 1, 2, 3, 4])
    schedule_type: str = "LatestGoodChange"
    schedule_last: str = ""
    time_zone: str = "local"
    show_automated: bool = False
    show_unreviewed: bool = True
    robomerge: str = "all"
    annotate_robomerge: bool = True
    author: str = ""
    type_filter: str = "All"
    badge_filter: str = ""
    pane_sizes: list[int] = field(default_factory=list)
    log_visible: bool = True
    log_height: int = 0
    status_details_open: bool = False
    status_details_height: int = 0
    id: str = field(default_factory=lambda: uuid.uuid4().hex)


class DesktopStore:
    def __init__(self, path: Path | None = None):
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        self.path = path or base / "kubuntu-ugs/desktop.json"
        self.profiles: list[DesktopProfile] = []
        self.options = {"bridge": "", "ide": "", "p4v": "p4v", "p4": "p4", "terminal": "konsole", "minimize_to_tray": False, "notifications": True, "tab_label": "Project", "linux_tools": [], "startup": False, "automation_port": 0}
        self.load_error = ""
        try:
            if self.path.exists():
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if data.get("version") != 2:
                    raise ValueError("Unsupported desktop settings version")
                self.options.update(data.get("options", {}))
                fields = set(DesktopProfile.__dataclass_fields__)
                self.profiles = [DesktopProfile(**{key: value for key, value in row.items() if key in fields}) for row in data.get("profiles", [])]
                defaults = asdict(DesktopProfile())
                for profile in self.profiles:
                    for key, value in asdict(profile).items():
                        if type(value) is not type(defaults[key]): raise ValueError(f"Invalid type for profile field {key}")
                    for key in ("editor_arguments", "archive_channels"):
                        if any(not isinstance(value, str) for value in getattr(profile, key)): raise ValueError(f"Invalid {key}")
                    if any(type(day) is not int or not 0 <= day <= 6 for day in profile.schedule_days): raise ValueError("Invalid schedule days")
                    if profile.pane_sizes and (len(profile.pane_sizes) != 3 or any(type(size) is not int or not 0 < size < 2**31 for size in profile.pane_sizes)):
                        raise ValueError("Invalid workspace pane sizes")
                    if any(not 0 <= height < 2**31 for height in (profile.log_height, profile.status_details_height)):
                        raise ValueError("Invalid workspace pane height")
                    datetime.strptime(profile.schedule_time, "%H:%M")
                    if profile.configuration not in ("Debug", "DebugGame", "Development"): raise ValueError("Invalid build configuration")
                    if not profile.id: raise ValueError("Empty profile identifier")
                if len({profile.id for profile in self.profiles}) != len(self.profiles): raise ValueError("Duplicate profile identifiers")
                for key in ("bridge", "ide", "p4v", "p4", "terminal", "tab_label"):
                    if not isinstance(self.options[key], str): raise ValueError(f"Invalid {key} option")
                for key in ("minimize_to_tray", "notifications", "startup"):
                    if type(self.options[key]) is not bool: raise ValueError(f"Invalid {key} option")
                if type(self.options["automation_port"]) is not int or not 0 <= self.options["automation_port"] <= 65535: raise ValueError("Invalid automation port")
                tools = self.options["linux_tools"]
                if not isinstance(tools, list) or any(not isinstance(tool, dict) or not isinstance(tool.get("name"), str) or not isinstance(tool.get("command"), str) for tool in tools): raise ValueError("Invalid Linux tool mappings")
        except (OSError, ValueError, TypeError, AttributeError) as error:
            self.profiles = []
            self.load_error = f"{self.path}: {error}. The original is preserved; saving is disabled."

    def save(self):
        if self.load_error:
            raise ValueError(self.load_error)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"version": 2, "options": self.options, "profiles": [asdict(profile) for profile in self.profiles]}, indent=2)
        fd, temporary = tempfile.mkstemp(prefix=".desktop-", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
                stream.write(payload + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)


def schedule_due(profile: DesktopProfile, now: datetime) -> bool:
    if not profile.scheduled or not isinstance(profile.schedule_days, list) or now.weekday() not in profile.schedule_days or profile.schedule_last == now.date().isoformat():
        return False
    try:
        hour, minute = map(int, profile.schedule_time.split(":"))
        scheduled = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    except (ValueError, TypeError):
        return False
    # Like a desktop timer, do not silently run a missed overnight sync on launch.
    return 0 <= (now - scheduled).total_seconds() < 60
