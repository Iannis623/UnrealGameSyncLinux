import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from install import update_existing_autostart, write_launcher
from unrealgamesynclinux import APP_COMMAND, desktop_quote


class LauncherTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform.startswith("linux"), "The installed launchers are Linux shell scripts")
    def test_legacy_launcher_forwards_arguments_to_the_new_command(self):
        with tempfile.TemporaryDirectory(prefix="ugs launcher ") as folder:
            canonical = Path(folder) / APP_COMMAND
            previous = canonical.with_name("kubuntu-ugs")
            write_launcher(canonical, 'printf "%s\\n" "$@"\n')
            write_launcher(previous, f'exec {shlex.quote(str(canonical))} "$@"\n')
            arguments = ["--system-theme", "ugs://openproject?a=b&c=d"]
            self.assertEqual(subprocess.check_output([previous, *arguments], text=True).splitlines(), arguments)

    def test_existing_autostart_uses_new_launcher_and_keeps_user_options(self):
        with tempfile.TemporaryDirectory(prefix="ugs startup ") as folder:
            root = Path(folder)
            launcher = root / ".local" / "bin" / APP_COMMAND
            legacy = launcher.with_name("kubuntu-ugs")
            old_release = root / "releases" / "older" / "venv" / "bin" / legacy.name
            old_release.parent.mkdir(parents=True)
            old_release.touch()
            config = root / "config"
            entry = config / "autostart" / "kubuntu-ugs.desktop"
            entry.parent.mkdir(parents=True)
            original = "[Desktop Entry]\nType=Application\nExec={} --system-theme\nHidden=true\n"
            with patch.dict(os.environ, {"XDG_CONFIG_HOME": str(config)}):
                for old_command in (legacy, old_release):
                    with self.subTest(old_command=old_command.name):
                        entry.write_text(original.format(desktop_quote(str(old_command))))
                        update_existing_autostart(launcher, legacy, root)
                        self.assertEqual(entry.read_text(), original.format(desktop_quote(str(launcher))))
                entry.write_text(original.format("custom-launcher"))
                update_existing_autostart(launcher, legacy, root)
                self.assertEqual(entry.read_text(), original.format("custom-launcher"))
