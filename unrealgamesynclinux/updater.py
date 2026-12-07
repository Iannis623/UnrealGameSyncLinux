"""Linux replacement for the Windows launcher distribution/update workflow."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import tempfile
from urllib.parse import urljoin, urlparse
from urllib.request import urlopen
import zipfile
from contextlib import contextmanager
import subprocess

from PySide6.QtCore import QThread, Signal


@contextmanager
def distribution_stream(url: str, p4_command: list[str] | None = None):
    if urlparse(url).scheme == "p4":
        with tempfile.TemporaryFile() as errors:
            process = subprocess.Popen([*(p4_command or ["p4"]), "-vnet.maxwait=30", "print", "-q", url[len("p4:"):]], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errors, shell=False)
            try:
                yield process.stdout
                if process.wait(timeout=30) != 0:
                    errors.seek(0)
                    raise OSError(errors.read(4096).decode("utf-8", "replace"))
            finally:
                if process.poll() is None: process.kill(); process.wait()
                if process.stdout: process.stdout.close()
    else:
        with urlopen(url, timeout=30) as response: yield response


def read_manifest(url: str, p4_command: list[str] | None = None) -> dict:
    if urlparse(url).scheme not in ("https", "http", "file", "p4"):
        raise ValueError("Use an HTTP(S) or local-file distribution manifest.")
    with distribution_stream(url, p4_command) as response:
        data = response.read(1024 * 1024 + 1)
    if len(data) > 1024 * 1024:
        raise ValueError("Update manifest exceeds 1 MiB.")
    manifest = json.loads(data)
    if manifest.get("platform") != "linux-x64" or not isinstance(manifest.get("version"), str):
        raise ValueError("The distribution does not describe a Linux x64 app package.")
    digest = manifest.get("sha256", "")
    if len(digest) != 64 or any(character not in "0123456789abcdefABCDEF" for character in digest):
        raise ValueError("The update manifest needs an archive SHA-256.")
    archive_url = manifest["archive_url"]
    manifest["archive_url"] = url.rsplit('/', 1)[0] + '/' + archive_url if urlparse(url).scheme == "p4" and not urlparse(archive_url).scheme else urljoin(url, archive_url)
    if urlparse(manifest["archive_url"]).scheme not in ("https", "http", "file", "p4"):
        raise ValueError("Unsupported update archive URL.")
    return manifest


def stage_update(manifest: dict, cache: Path, p4_command: list[str] | None = None) -> Path:
    cache.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix="ugs-update-", dir=cache))
    archive = directory / "package.zip"
    digest = hashlib.sha256()
    with distribution_stream(manifest["archive_url"], p4_command) as response, archive.open("wb") as output:
        size = 0
        while chunk := response.read(1024 * 1024):
            size += len(chunk)
            if size > 512 * 1024 * 1024: raise ValueError("Update archive exceeds 512 MiB.")
            digest.update(chunk); output.write(chunk)
    if digest.hexdigest().casefold() != manifest["sha256"].casefold():
        raise ValueError("Update SHA-256 does not match the distribution manifest.")
    unpacked = directory / "unpacked"; unpacked.mkdir()
    with zipfile.ZipFile(archive) as bundle:
        entries = bundle.infolist()
        if sum(entry.file_size for entry in entries) > 1024 * 1024 * 1024:
            raise ValueError("Expanded update exceeds 1 GiB.")
        for entry in entries:
            relative = PurePosixPath(entry.filename)
            mode = entry.external_attr >> 16
            if relative.is_absolute() or ".." in relative.parts or "\\" in entry.filename or ":" in entry.filename or mode & 0o170000 == 0o120000:
                raise ValueError("Update archive contains an unsafe path or symbolic link.")
            target = unpacked.joinpath(*relative.parts)
            if entry.is_dir(): target.mkdir(parents=True, exist_ok=True); continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(entry) as source, target.open("wb") as output: shutil.copyfileobj(source, output)
            target.chmod(0o755 if mode & 0o111 else 0o644)
    roots = [path.parent for path in unpacked.glob("*/install.sh")]
    if len(roots) != 1 or not (roots[0] / "runtime/UgsBridge").is_file() or not (roots[0] / "pyproject.toml").is_file():
        raise ValueError("The archive does not contain a complete frontend/backend installation.")
    return roots[0]


class UpdateWorker(QThread):
    completed = Signal(object)
    failed = Signal(str)

    def __init__(self, manifest_url: str, cache: Path, download: bool = False, parent=None, p4_command=None):
        super().__init__(parent); self.url = manifest_url; self.cache = cache; self.download = download; self.p4_command = p4_command

    def run(self):
        try:
            manifest = read_manifest(self.url, self.p4_command)
            result = {"manifest": manifest}
            if self.download: result["directory"] = str(stage_update(manifest, self.cache, self.p4_command))
            self.completed.emit(result)
        except Exception as error: self.failed.emit(str(error))
