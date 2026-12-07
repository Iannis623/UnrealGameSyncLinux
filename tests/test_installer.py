import contextlib
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import install


@unittest.skipUnless(sys.platform.startswith("linux"), "The installer targets Linux x64")
class InstallerTests(unittest.TestCase):
    def test_source_install_uses_bundled_sdk_and_removes_temporary_runtime(self):
        with tempfile.TemporaryDirectory(prefix="ugs installer ") as directory:
            checkout = Path(directory).resolve()
            engine = checkout / "Engine"
            (engine / "Source").mkdir(parents=True)
            dotnet = engine / "Binaries/ThirdParty/DotNet/10.0/linux-x64/dotnet"
            dotnet.parent.mkdir(parents=True)
            dotnet.touch(mode=0o755)
            target = checkout / "install"
            with (
                patch.object(sys, "argv", ["install.py", "--engine", str(checkout), "--prefix", str(target)]),
                patch("install.platform.machine", return_value="x86_64"),
                patch("install.os.geteuid", return_value=1000),
                patch("install.subprocess.run") as build,
                patch("install.install_release", return_value=0) as install_release,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(install.main(), 0)

            arguments = build.call_args.args[0]
            self.assertEqual(arguments[2:6], ["--engine", str(engine), "--dotnet", str(dotnet)])
            runtime = Path(arguments[arguments.index("--output") + 1])
            self.assertEqual(arguments[-2:], ["--artifacts-path", str(runtime.parent / "artifacts")])
            install_release.assert_called_once_with(
                Path(install.__file__).resolve().parent, runtime, target, None, engine=engine, dotnet=None,
            )
            self.assertFalse(runtime.parent.exists())

    def test_backend_build_failure_leaves_the_existing_install_alone(self):
        with tempfile.TemporaryDirectory() as directory:
            checkout = Path(directory).resolve()
            dotnet = checkout / "dotnet"
            dotnet.touch(mode=0o755)
            with (
                patch.object(sys, "argv", ["install.py", "--engine", str(checkout), "--dotnet", str(dotnet)]),
                patch("install.platform.machine", return_value="x86_64"),
                patch("install.os.geteuid", return_value=1000),
                patch("install.subprocess.run", side_effect=subprocess.CalledProcessError(1, ["dotnet"])),
                patch("install.install_release") as install_release,
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(io.StringIO()) as errors,
            ):
                self.assertEqual(install.main(), 1)

            install_release.assert_not_called()
            self.assertIn("The previous launcher is preserved", errors.getvalue())
