from pathlib import Path
import hashlib
import json
import tempfile
import unittest
import zipfile

from unrealgamesynclinux.updater import read_manifest, stage_update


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


if __name__ == "__main__": unittest.main()
