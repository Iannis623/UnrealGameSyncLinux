#!/usr/bin/env python3
"""Build an amd64 Debian package for the source installer and launcher."""

import argparse
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


PACKAGE_FILES = Path(__file__).resolve().parent
ROOT = PACKAGE_FILES.parents[1]
PACKAGE = "unrealgamesynclinux"


def copy_file(source, destination, mode=0o644):
    if source.is_symlink():
        raise ValueError(f"Package input is a symbolic link: {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)
    destination.chmod(mode)


def package_version():
    match = re.search(r'^version = "(\d+\.\d+\.\d+)"$', (ROOT / "pyproject.toml").read_text(), re.MULTILINE)
    if not match:
        raise ValueError("No stable version found in pyproject.toml")
    version = match.group(1)
    if f'__version__ = "{version}"' not in (ROOT / PACKAGE / "__init__.py").read_text().splitlines():
        raise ValueError("The package and application versions must match")
    return version + "-1"


def stage_package(root, version):
    share = root / "usr/share"
    app = share / PACKAGE
    source = app / "source"
    files = ("pyproject.toml", "install.py", "install.sh", "build_backend.py", "README.md",
             "LICENSE", "THIRD_PARTY_NOTICES.txt")
    for path in [*(ROOT / name for name in files), *sorted((ROOT / "bridge").glob("*.cs")),
                 ROOT / "bridge/UgsBridge.csproj", *sorted((ROOT / PACKAGE).glob("*.py")), ROOT / PACKAGE / "ugs.svg"]:
        copy_file(path, source / path.relative_to(ROOT))
    copy_file(PACKAGE_FILES / "launcher.py", app / "launcher.py")
    copy_file(PACKAGE_FILES / PACKAGE, root / "usr/bin" / PACKAGE, 0o755)
    copy_file(PACKAGE_FILES / "kubuntu-ugs.desktop", share / "applications/kubuntu-ugs.desktop")
    copy_file(ROOT / PACKAGE / "ugs.svg", share / f"icons/hicolor/scalable/apps/{PACKAGE}.svg")
    copy_file(ROOT / "LICENSE", share / f"doc/{PACKAGE}/copyright")

    control = root / "DEBIAN"
    control.mkdir()
    (control / "control").write_text(
        f"Package: {PACKAGE}\n"
        f"Version: {version}\n"
        "Architecture: amd64\n"
        "Section: devel\n"
        "Priority: optional\n"
        "Maintainer: UnrealGameSyncLinux contributors <27363004+Iannis623@users.noreply.github.com>\n"
        "Homepage: https://github.com/Iannis623/UnrealGameSyncLinux\n"
        "Depends: bash, ca-certificates, python3 (>= 3.10), python3-venv, libegl1, libfontconfig1, libgl1, libxcb-cursor0, libxkbcommon-x11-0, x-terminal-emulator, zenity | kdialog\n"
        "Description: UnrealGameSyncLinux desktop launcher and source installer\n"
        " Installs a desktop launcher that builds the UnrealGameSync bridge from\n"
        " a compatible Unreal Engine source checkout on first use.\n",
        encoding="utf-8",
    )
    (control / "control").chmod(0o644)
    root.chmod(0o755)
    for directory in root.rglob("*"):
        if directory.is_dir():
            directory.chmod(0o755)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "dist")
    args = parser.parse_args()
    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=True)
    version = package_version()
    package = output / f"{PACKAGE}_{version}_amd64.deb"
    with tempfile.TemporaryDirectory(prefix="ugs-deb-", dir=output) as directory:
        staging = Path(directory) / "package"
        stage_package(staging, version)
        # Build beside the final path, then replace it after a successful build.
        temporary_package = Path(directory) / package.name
        subprocess.run(["dpkg-deb", "--root-owner-group", "--build", str(staging), str(temporary_package)], check=True)
        temporary_package.replace(package)
    print(package)


if __name__ == "__main__":
    main()
