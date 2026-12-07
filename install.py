#!/usr/bin/env python3
"""Per-user Kubuntu installer. No root privileges or system Python modifications."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import platform
import shlex
import shutil
import subprocess
import sys
import tempfile
import venv
import uuid

from unrealgamesynclinux import APP_COMMAND, APP_ICON, APP_NAME, __version__, desktop_quote


def write_launcher(launcher: Path, script: str) -> None:
    temporary = launcher.with_name(f".{launcher.name}-{uuid.uuid4().hex}")
    try:
        temporary.write_text(f"#!/bin/sh\n{script}", encoding="utf-8")
        temporary.chmod(0o755)
        os.replace(temporary, launcher)
    finally:
        temporary.unlink(missing_ok=True)


def update_existing_autostart(launcher: Path, legacy: Path, install_prefix: Path) -> None:
    config_dir = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    entry = config_dir / "autostart/kubuntu-ugs.desktop"
    if not entry.is_file() or entry.is_symlink():
        return

    previous = entry.read_text(encoding="utf-8")
    old_locations = [legacy, *install_prefix.glob(f"releases/*/venv/bin/{legacy.name}"), Path(legacy.name)]
    old_commands = [form for path in old_locations for form in (desktop_quote(str(path)), str(path))]
    new_command = desktop_quote(str(launcher))
    lines = previous.splitlines(keepends=True)
    for index, line in enumerate(lines):
        if not line.startswith("Exec="):
            continue
        for command in old_commands:
            prefix = f"Exec={command}"
            if line.startswith(prefix):
                remainder = line[len(prefix):]
                if not remainder or remainder[0].isspace():
                    lines[index] = f"Exec={new_command}{remainder}"
                    break
        break
    updated = "".join(lines)
    if updated != previous:
        entry.write_text(updated, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=f"Install {APP_NAME} for the current user")
    parser.add_argument("--engine", type=Path, help="Local Unreal Engine source checkout (or its Engine directory)")
    parser.add_argument("--dotnet", type=Path, help="Path to a .NET 10 SDK executable for the backend build")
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
    if platform.machine().lower() not in ("x86_64", "amd64"):
        parser.error("This installer supports Linux x64.")
    if args.dotnet and not args.engine:
        parser.error("--dotnet requires --engine.")

    source = Path(__file__).resolve().parent
    target = args.prefix.expanduser().resolve()
    if args.engine is None:
        return install_release(source, source / "runtime", target, bootstrap)

    engine = args.engine.expanduser().resolve()
    if (engine / "Engine" / "Source").is_dir():
        engine = engine / "Engine"
    bundled_sdk = engine / "Binaries/ThirdParty/DotNet/10.0/linux-x64/dotnet"
    if args.dotnet:
        dotnet = shutil.which(str(args.dotnet.expanduser().resolve()))
    else:
        dotnet = shutil.which(str(bundled_sdk)) or shutil.which("dotnet")
    if not dotnet:
        parser.error("A .NET 10 SDK is required. Install it or pass --dotnet /path/to/dotnet.")

    with tempfile.TemporaryDirectory(prefix="unrealgamesynclinux-build-") as directory:
        build = Path(directory)
        runtime = build / "runtime"
        print("Building the UnrealGameSync backend from your local Engine source.", flush=True)
        try:
            subprocess.run(
                [
                    sys.executable, str(source / "build_backend.py"), "--engine", str(engine),
                    "--dotnet", dotnet, "--output", str(runtime),
                    "--artifacts-path", str(build / "artifacts"),
                ],
                check=True,
            )
        except (OSError, subprocess.CalledProcessError) as exc:
            print(f"Backend build failed: {exc}. The previous launcher is preserved.", file=sys.stderr)
            return 1
        return install_release(
            source, runtime, target, bootstrap, engine=engine,
            dotnet=Path(dotnet) if args.dotnet else None,
        )


def install_release(
    source: Path, local_runtime: Path, target: Path, bootstrap: Path | None,
    *, engine: Path | None = None, dotnet: Path | None = None,
) -> int:
    local_backend = local_runtime / "UgsBridge"
    if not local_backend.is_file():
        print("The Linux backend is missing. Run bash install.sh --engine /path/to/UnrealEngine/Engine.", file=sys.stderr)
        return 1
    with local_backend.open("rb") as backend_file:
        if backend_file.read(4) != b"\x7fELF":
            print("The local backend is not a Linux ELF executable.", file=sys.stderr)
            return 1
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
    cli = environment / "bin" / APP_COMMAND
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
    launcher = bin_dir / APP_COMMAND
    legacy = bin_dir / "kubuntu-ugs"
    launcher_env = {
        "UGS_BRIDGE": backend,
        "UGS_INSTALL_PREFIX": target,
        "UGS_INSTALL_ENGINE": engine,
        "UGS_INSTALL_DOTNET": dotnet,
        "UGS_INSTALL_PIP_BOOTSTRAP": bootstrap,
    }
    exports = "".join(f"export {key}={shlex.quote(str(value))}\n" for key, value in launcher_env.items() if value is not None)
    write_launcher(launcher, exports + f'exec {shlex.quote(str(cli))} "$@"\n')
    write_launcher(legacy, f'exec {shlex.quote(str(launcher))} "$@"\n')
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
    try:
        update_existing_autostart(launcher, legacy, target)
    except (OSError, UnicodeError) as exc:
        print(f"Could not update the existing autostart entry: {exc}", file=sys.stderr)
    cache_tool = shutil.which("update-desktop-database")
    if cache_tool:
        subprocess.run([cache_tool, str(applications)], check=False)
    print(f"Installed. Open '{APP_NAME}' from the application menu.\nOr run: {launcher}\nInstall p4/P4V separately if you use their terminal or desktop integrations.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
