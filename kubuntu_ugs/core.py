"""Configuration and command construction, independent of Qt."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import os
from pathlib import Path
import re
import shlex
import tempfile
import uuid


@dataclass
class Profile:
    name: str = "My workspace"
    directory: str = ""
    ugs: str = "ugs"
    p4: str = "p4"
    scope: str = ""
    port: str = ""
    user: str = ""
    client: str = ""
    sync_selected: str = "sync {change}"
    sync_latest: str = "sync"
    build: str = "build"
    status: str = "status"
    editor: str = ""
    project: str = ""
    id: str = field(default_factory=lambda: uuid.uuid4().hex)

    def environment(self) -> dict[str, str]:
        env = dict(os.environ)
        for key, value in (("P4PORT", self.port), ("P4USER", self.user), ("P4CLIENT", self.client)):
            if value.strip():
                env[key] = value.strip()
        return env

    def cwd(self) -> str:
        path = Path(self.directory).expanduser()
        if not self.directory.strip() or not path.is_dir():
            raise ValueError("Choose an existing workspace directory in Workspace settings.")
        return str(path.resolve())


def config_path() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "kubuntu-ugs" / "profiles.json"


def load_profiles(path: Path) -> tuple[list[Profile], str]:
    if not path.exists():
        return [], ""
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("version") != 1:
        raise ValueError("Unsupported profile format; the original file has been preserved.")
    fields = set(Profile.__dataclass_fields__)
    profiles = [Profile(**{k: v for k, v in row.items() if k in fields}) for row in data["profiles"]]
    if any(not isinstance(v, str) for p in profiles for v in asdict(p).values()):
        raise ValueError("Profile fields must be strings.")
    if len({p.id for p in profiles}) != len(profiles):
        raise ValueError("Duplicate profile identifiers.")
    return profiles, str(data.get("active", ""))


def save_profiles(path: Path, profiles: list[Profile], active: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"version": 1, "active": active, "profiles": [asdict(p) for p in profiles]}, indent=2)
    fd, temporary = tempfile.mkstemp(prefix=".profiles-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(payload + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def tokens(text: str) -> list[str]:
    """POSIX quoting even on Windows; commands never go through a shell."""
    try:
        result = shlex.split(text)
    except ValueError as exc:
        raise ValueError(f"Check command quoting: {exc}") from exc
    if not result or not result[0] or any("\x00" in item for item in result):
        raise ValueError("Enter a command with a nonempty executable/argument and no NUL characters.")
    return result


def ugs_command(profile: Profile, template: str, change: str = "") -> list[str]:
    # Split before replacing so changelist interpolation can never add argv entries.
    arguments = tokens(template)
    if "{change}" in template:
        if not re.fullmatch(r"[1-9][0-9]*", change):
            raise ValueError("Select a submitted changelist first.")
        arguments = [arg.replace("{change}", change) for arg in arguments]
    if any("{" in arg or "}" in arg for arg in arguments):
        raise ValueError("Only the {change} command placeholder is supported.")
    return tokens(profile.ugs) + arguments


def changes_command(profile: Profile) -> list[str]:
    scope = profile.scope.strip()
    if not scope.startswith("//") or not scope.endswith("/...") or any(c in scope for c in "@#\n\r\x00") or scope == "//...":
        raise ValueError("Set a scoped changelist path, for example //depot/Main/... or //my-client/... (no revision suffix).")
    return tokens(profile.p4) + ["-z", "tag", "-Mj", "changes", "-l", "-s", "submitted", "-m", "100", scope]


@dataclass(frozen=True)
class Change:
    number: int
    timestamp: int
    user: str
    description: str


def parse_changes(output: str) -> list[Change]:
    changes: dict[int, Change] = {}
    for line in output.splitlines():
        if not line.strip():
            continue
        try:
            item = json.loads(line)
            if not isinstance(item, dict):
                raise ValueError("Expected a JSON object")
            if int(item.get("severity", 0)) >= 3 or item.get("code") == "error":
                raise ValueError(str(item.get("data", "Perforce reported an error")))
            if "change" in item:
                change = Change(int(item["change"]), int(item.get("time", 0)), str(item.get("user", "")), str(item.get("desc", "")))
                changes[change.number] = change
        except (ValueError, TypeError) as exc:
            raise ValueError(f"Cannot read Perforce JSON: {exc}. Check the output and your p4 version.") from exc
    return sorted(changes.values(), key=lambda c: c.number, reverse=True)
