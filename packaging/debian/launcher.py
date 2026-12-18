#!/usr/bin/env python3
"""First-run setup for the Debian package."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


APP_NAME = "UnrealGameSyncLinux"
APP_COMMAND = "unrealgamesynclinux"
PACKAGE_DIR = Path(__file__).resolve().parent
INSTALLER_SOURCE = PACKAGE_DIR / "source"
ENGINE_PROJECT = Path("Source/Programs/UnrealGameSync/UnrealGameSyncShared/UnrealGameSyncShared.csproj")


def install(engine, dotnet):
    with tempfile.TemporaryDirectory(prefix="unrealgamesynclinux-setup-") as directory:
        # Python package builds need a writable source copy.
        source = Path(directory) / "source"
        shutil.copytree(INSTALLER_SOURCE, source)
        command = [sys.executable, str(source / "install.py"), "--engine", str(engine)]
        if dotnet:
            command += ["--dotnet", str(dotnet)]
        return subprocess.run(command).returncode


def choose_engine():
    kdialog = shutil.which("kdialog")
    zenity = shutil.which("zenity")
    use_kdialog = kdialog and ("KDE" in os.environ.get("XDG_CURRENT_DESKTOP", "").split(":") or not zenity)
    prompt = "Select your Unreal Engine source checkout"
    if use_kdialog:
        picker = [kdialog, "--title", prompt, "--getexistingdirectory", str(Path.home())]
        error = [kdialog, "--title", APP_NAME, "--error"]
    elif zenity:
        picker = [zenity, "--file-selection", "--directory", f"--title={prompt}", f"--filename={Path.home()}/"]
        error = [zenity, f"--title={APP_NAME}", "--error", "--text"]
    else:
        raise RuntimeError("Run /usr/bin/unrealgamesynclinux --setup --engine /path/to/UnrealEngine from a terminal.")

    while True:
        choice = subprocess.run(picker, stdout=subprocess.PIPE, text=True)
        if choice.returncode != 0:
            return None
        path = Path(choice.stdout.rstrip("\n"))
        if (path / ENGINE_PROJECT).is_file() or (path / "Engine" / ENGINE_PROJECT).is_file():
            return path
        subprocess.run([*error, "Select a compatible Unreal Engine source checkout or its Engine folder."])


def desktop_setup(dotnet, app_args):
    engine = choose_engine()
    if engine is None:
        return 0
    terminal = shutil.which("x-terminal-emulator")
    if terminal is None:
        raise RuntimeError("Open a terminal and run /usr/bin/unrealgamesynclinux --setup --engine with your checkout path.")
    command = [terminal, "-e", sys.executable, str(Path(__file__).resolve()),
               "--setup", "--engine", str(engine), "--open"]
    if dotnet:
        command += ["--dotnet", str(dotnet)]
    return subprocess.run([*command, "--", *app_args]).returncode


def main(argv):
    user_launcher = Path.home() / ".local/bin" / APP_COMMAND
    if argv[:1] == ["--setup"]:
        parser = argparse.ArgumentParser(prog=f"{APP_COMMAND} --setup")
        parser.add_argument("--engine", type=Path, help="Local Unreal Engine source checkout or its Engine folder")
        parser.add_argument("--dotnet", type=Path, help="Path to a .NET 10 SDK executable")
        parser.add_argument("--open", action="store_true", help=argparse.SUPPRESS)
        parser.add_argument("app_args", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)
        args = parser.parse_args(argv[1:])
        app_args = args.app_args[1:] if args.app_args[:1] == ["--"] else args.app_args
        if args.engine is None:
            return desktop_setup(args.dotnet, app_args)
        result = install(args.engine, args.dotnet)
        if args.open:
            if result == 0:
                subprocess.Popen([str(user_launcher), *app_args], start_new_session=True,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            elif sys.stdin.isatty():
                try:
                    input("Press Enter to close this window.")
                except EOFError:
                    pass
        return result

    system_launcher = PACKAGE_DIR.parent.parent / "bin" / APP_COMMAND
    if (user_launcher.is_file() and os.access(user_launcher, os.X_OK)
            and user_launcher.resolve() != system_launcher.resolve()):
        os.execv(user_launcher, [str(user_launcher), *argv])
    return desktop_setup(None, argv)


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except (OSError, RuntimeError) as error:
        print(f"{APP_NAME}: {error}", file=sys.stderr)
        raise SystemExit(1)
