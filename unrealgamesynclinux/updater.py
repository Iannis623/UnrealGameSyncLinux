"""Discover and stage UnrealGameSyncLinux updates."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tempfile
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen
import zipfile

from PySide6.QtCore import QThread, Signal


GITHUB_REPOSITORY = "Iannis623/UnrealGameSyncLinux"
GITHUB_LATEST_RELEASE = f"https://api.github.com/repos/{GITHUB_REPOSITORY}/releases/latest"
SHA256 = re.compile(r"[0-9a-fA-F]{64}")
STABLE_VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")


def version_parts(version: str) -> tuple[int, ...]:
    match = STABLE_VERSION.fullmatch(version)
    if not match:
        raise ValueError(f"Invalid stable release version: {version}")
    return tuple(int(part) for part in match.groups())


def read_github_release() -> dict:
    request = Request(GITHUB_LATEST_RELEASE, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "UnrealGameSyncLinux",
    })
    with urlopen(request, timeout=30) as response:
        release = read_update_json(response)
    tag = release.get("tag_name", "")
    if not isinstance(tag, str) or not tag.startswith("v") or release.get("draft") or release.get("prerelease"):
        raise ValueError("GitHub did not return a stable UnrealGameSyncLinux release.")
    version = tag[1:]
    version_parts(version)
    name = f"UnrealGameSyncLinux-{version}-source.zip"
    archive_url = f"https://github.com/{GITHUB_REPOSITORY}/releases/download/{tag}/{name}"
    result = {"version": version, "source": True}
    for asset in release.get("assets", []):
        digest = asset.get("digest") or ""
        if (
            asset.get("name") == name
            and asset.get("state") == "uploaded"
            and asset.get("browser_download_url") == archive_url
            and isinstance(digest, str)
            and digest.startswith("sha256:")
            and SHA256.fullmatch(digest[7:])
        ):
            result.update(archive_url=archive_url, sha256=digest[7:])
            break
    return result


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


def read_update_json(response) -> dict:
    data = response.read(1024 * 1024 + 1)
    if len(data) > 1024 * 1024:
        raise ValueError("Update metadata exceeds 1 MiB.")
    value = json.loads(data)
    if not isinstance(value, dict):
        raise ValueError("Update metadata must be a JSON object.")
    return value


def read_manifest(url: str, p4_command: list[str] | None = None) -> dict:
    if urlparse(url).scheme not in ("https", "http", "file", "p4"):
        raise ValueError("Use an HTTP(S) or local-file distribution manifest.")
    with distribution_stream(url, p4_command) as response:
        manifest = read_update_json(response)
    if manifest.get("platform") != "linux-x64" or not isinstance(manifest.get("version"), str):
        raise ValueError("The distribution does not describe a Linux x64 app package.")
    digest = manifest.get("sha256", "")
    if not isinstance(digest, str) or not SHA256.fullmatch(digest):
        raise ValueError("The update manifest needs an archive SHA-256.")
    archive_url = manifest["archive_url"]
    manifest["archive_url"] = url.rsplit('/', 1)[0] + '/' + archive_url if urlparse(url).scheme == "p4" and not urlparse(archive_url).scheme else urljoin(url, archive_url)
    if urlparse(manifest["archive_url"]).scheme not in ("https", "http", "file", "p4"):
        raise ValueError("Unsupported update archive URL.")
    manifest["source"] = False
    return manifest


def stage_update(manifest: dict, cache: Path, p4_command: list[str] | None = None) -> Path:
    cache.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix="ugs-update-", dir=cache))
    try:
        return unpack_update(manifest, directory, p4_command)
    except Exception:
        shutil.rmtree(directory, ignore_errors=True)
        raise


def unpack_update(manifest: dict, directory: Path, p4_command: list[str] | None) -> Path:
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
    if len(roots) != 1 or not (roots[0] / "pyproject.toml").is_file():
        raise ValueError("The archive does not contain an UnrealGameSyncLinux installer.")
    root = roots[0]
    if manifest.get("source"):
        required = ("install.py", "build_backend.py", "bridge/UgsBridge.csproj", "unrealgamesynclinux/__init__.py")
        if not all((root / filename).is_file() for filename in required) or (root / "runtime").exists():
            raise ValueError("The archive does not contain a complete source-only installation.")
        expected_version = f'version = "{manifest["version"]}"'
        if expected_version not in (root / "pyproject.toml").read_text(encoding="utf-8").splitlines():
            raise ValueError("The source installer version does not match the GitHub release.")
    elif not (root / "runtime/UgsBridge").is_file():
        raise ValueError("The archive does not contain the Linux backend.")
    archive.unlink()
    return root


class UpdateWorker(QThread):
    completed = Signal(object)
    failed = Signal(str)

    def __init__(self, source: str | dict, cache: Path, parent=None, p4_command=None):
        super().__init__(parent)
        self.source = source
        self.cache = cache
        self.p4_command = p4_command

    def run(self):
        try:
            if isinstance(self.source, dict):
                result = {"manifest": self.source, "directory": stage_update(self.source, self.cache, self.p4_command)}
            else:
                manifest = read_manifest(self.source, self.p4_command) if self.source else read_github_release()
                result = {"manifest": manifest}
            self.completed.emit(result)
        except Exception as error: self.failed.emit(str(error))
