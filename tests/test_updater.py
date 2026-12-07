from io import BytesIO
from pathlib import Path
import hashlib
import json
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from unrealgamesynclinux.updater import GITHUB_LATEST_RELEASE, GITHUB_REPOSITORY, read_github_release, read_manifest, stage_update, version_parts


class UpdateTests(unittest.TestCase):
    def make_package(self, directory, malicious=False):
        package = directory / "update.zip"
        with zipfile.ZipFile(package, "w") as bundle:
            bundle.writestr("kubuntu-ugs/install.sh", "#!/bin/sh\n")
            bundle.writestr("kubuntu-ugs/pyproject.toml", "[project]\n")
            bundle.writestr("kubuntu-ugs/runtime/UgsBridge", b"\x7fELFfixture")
            if malicious: bundle.writestr("../escape.txt", "escape")
        manifest = {"version": "1.1.1", "platform": "linux-x64", "archive_url": "update.zip", "sha256": hashlib.sha256(package.read_bytes()).hexdigest()}
        path = directory / "manifest.json"; path.write_text(json.dumps(manifest))
        return read_manifest(path.as_uri())

    def test_complete_update_download_hash_and_safe_staging(self):
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            manifest = self.make_package(directory)
            staged = stage_update(manifest, directory / "cache")
            self.assertTrue((staged / "runtime/UgsBridge").is_file())

    def test_rejects_checksum_mismatch_and_archive_escape(self):
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            manifest = self.make_package(directory)
            manifest["sha256"] = "0" * 64
            with self.assertRaises(ValueError): stage_update(manifest, directory / "cache")
            manifest = self.make_package(directory, malicious=True)
            with self.assertRaises(ValueError): stage_update(manifest, directory / "cache")
            self.assertFalse((directory / "escape.txt").exists())
            self.assertEqual(list((directory / "cache").iterdir()), [])

    def test_github_release_uses_only_the_named_source_asset_with_a_digest(self):
        name = "UnrealGameSyncLinux-1.1.10-source.zip"
        url = f"https://github.com/{GITHUB_REPOSITORY}/releases/download/v1.1.10/{name}"
        asset = {"name": name, "browser_download_url": url, "digest": "sha256:" + "a" * 64, "state": "uploaded"}
        release = {"tag_name": "v1.1.10", "assets": [asset]}
        with patch("unrealgamesynclinux.updater.urlopen", return_value=BytesIO(json.dumps(release).encode())) as fetch:
            manifest = read_github_release()
        self.assertEqual(fetch.call_args.args[0].full_url, GITHUB_LATEST_RELEASE)
        self.assertEqual(manifest, {"version": "1.1.10", "source": True, "archive_url": url, "sha256": "a" * 64})
        self.assertGreater(version_parts(manifest["version"]), version_parts("1.1.9"))

        for invalid in ({"digest": None}, {"browser_download_url": "https://example.com/package.zip"}):
            with self.subTest(invalid=invalid):
                release["assets"] = [{**asset, **invalid}]
                with patch("unrealgamesynclinux.updater.urlopen", return_value=BytesIO(json.dumps(release).encode())):
                    self.assertNotIn("archive_url", read_github_release())

    def test_source_update_stages_without_a_compiled_backend(self):
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            package = directory / "source.zip"
            with zipfile.ZipFile(package, "w") as bundle:
                root = "UnrealGameSyncLinux-1.1.10"
                for filename in ("install.sh", "install.py", "build_backend.py", "bridge/UgsBridge.csproj", "unrealgamesynclinux/__init__.py"):
                    bundle.writestr(f"{root}/{filename}", "")
                bundle.writestr(f"{root}/pyproject.toml", '[project]\nversion = "1.1.10"\n')
            manifest = {"version": "1.1.10", "source": True, "archive_url": package.as_uri(), "sha256": hashlib.sha256(package.read_bytes()).hexdigest()}
            staged = stage_update(manifest, directory / "cache")
            self.assertTrue((staged / "build_backend.py").is_file())
            self.assertFalse((staged / "runtime").exists())
            with self.assertRaisesRegex(ValueError, "version does not match"):
                stage_update({**manifest, "version": "1.1.11"}, directory / "cache")


if __name__ == "__main__": unittest.main()
