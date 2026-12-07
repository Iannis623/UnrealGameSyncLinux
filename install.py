#!/usr/bin/env python3
"""Per-user Kubuntu installer. No root privileges or system Python modifications."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import venv
import platform
import uuid

from unrealgamesynclinux import APP_ICON, APP_NAME, __version__


def desktop_quote(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("`", "\\`").replace("$", "\\$").replace("%", "%%")
    return f'"{escaped}"'


def main() -> int:
    parser = argparse.ArgumentParser(description=f"Install {APP_NAME} for the current user")
    parser.add_argument("--prefix", type=Path, default=Path.home() / ".local" / "share" / "kubuntu-ugs", help="Installation directory (default: ~/.local/share/kubuntu-ugs)")
    parser.add_argument("--pip-bootstrap", type=Path, help="Local pip.pyz to use if system Python lacks ensurepip")
    args = parser.parse_args()
    bootstrap = args.pip_bootstrap.expanduser().resolve() if args.pip_bootstrap else None
    if bootstrap is not None and not bootstrap.is_file():
        parser.error("--pip-bootstrap requires an existing pip.pyz file.")
    if not sys.platform.startswith("linux"):
        parser.error("Run this installer on the Linux PC. Windows can run the source for development.")
    if sys.version_info < (3, 10):
        parser.error("Python 3.10 or newer is required.")
    if os.geteuid() == 0:
        parser.error("Run as your desktop user, without sudo.")
    source = Path(__file__).resolve().parent
    if platform.machine().lower() not in ("x86_64", "amd64"):
        parser.error("This installer supports Linux x64.")
    local_runtime = source / "runtime"
    local_backend = local_runtime / "UgsBridge"
    if not local_backend.is_file():
        parser.error("Build the backend first with python3 build_backend.py --engine /path/to/UnrealEngine/Engine")
    with local_backend.open("rb") as backend_file:
        if backend_file.read(4) != b"\x7fELF":
            parser.error("The local backend is not a Linux ELF executable.")
    target = args.prefix.expanduser().resolve()
    target.mkdir(parents=True, exist_ok=True)
    release = target / "releases" / (f"{__version__}-" + uuid.uuid4().hex[:10])
    release.mkdir(parents=True, exist_ok=True)
    environment = release / "venv"
    print(f"Creating Python environment: {environment}", flush=True)
    try:
        venv.EnvBuilder(with_pip=bootstrap is None).create(environment)
        python = str(environment / "bin" / "python")
        if bootstrap is None:
            pip = [python, "-m", "pip"]
            packages = [str(source)]
        else:
            pip = [python, str(bootstrap)]
            packages = ["pip", str(source)]
        subprocess.run([*pip, "install", "--upgrade", *packages], check=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"Installation failed: {exc}\nEnsure python3-venv is installed and PyPI is reachable. No desktop launcher was installed.", file=sys.stderr)
        return 1
    cli = environment / "bin" / "kubuntu-ugs"
    runtime = release / "runtime"
    shutil.copytree(local_runtime, runtime)
    for filename in ("LICENSE", "THIRD_PARTY_NOTICES.txt", "README.md"):
        shutil.copy2(source / filename, release / filename)
    backend = runtime / "UgsBridge"
    backend.chmod(0o755)
    try:
        subprocess.run([str(backend), "--self-test"], check=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"The Linux runtime self-test failed: {exc}. The previous launcher is preserved.", file=sys.stderr)
        return 1
    icon = release / APP_ICON.name
    shutil.copy2(APP_ICON, icon)
    bin_dir = Path.home() / ".local" / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    launcher = bin_dir / "kubuntu-ugs"
    temporary_launcher = launcher.with_name(".kubuntu-ugs-" + uuid.uuid4().hex)
    temporary_launcher.write_text(f'#!/bin/sh\nexport UGS_BRIDGE={shlex.quote(str(backend))}\nexport UGS_INSTALL_PREFIX={shlex.quote(str(target))}\nexec {shlex.quote(str(cli))} "$@"\n', encoding="utf-8")
    temporary_launcher.chmod(0o755)
    os.replace(temporary_launcher, launcher)
    data_dir = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share").expanduser()
    if not data_dir.is_absolute():
        data_dir = Path.home() / ".local" / "share"
    applications = data_dir / "applications"
    applications.mkdir(parents=True, exist_ok=True)
    desktop = applications / "kubuntu-ugs.desktop"
    desktop.write_text(
        f"[Desktop Entry]\nType=Application\nVersion=1.0\nName={APP_NAME}\n"
        "Comment=Native desktop using the source-built UnrealGameSync core\n"
        f"Exec={desktop_quote(str(launcher))} %u\nIcon={icon}\nTerminal=false\nCategories=Development;\nStartupNotify=true\nMimeType=x-scheme-handler/ugs;\n",
        encoding="utf-8",
    )
    cache_tool = shutil.which("update-desktop-database")
    if cache_tool:
        subprocess.run([cache_tool, str(applications)], check=False)
    print(f"Installed. Open '{APP_NAME}' from the application menu.\nOr run: {launcher}\nInstall p4/P4V separately if you use their terminal or desktop integrations.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
