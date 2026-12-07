#!/usr/bin/env python3
"""Build the matching Linux runtime from an existing licensed Unreal source tree."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess


def read_cleanup_defaults(engine):
    form = engine / "Source/Programs/UnrealGameSync/UnrealGameSync/Forms/CleanWorkspaceWindow.cs"
    if not form.is_file():
        return None
    code = form.read_text(encoding="utf-8-sig")
    defaults = {}
    for kind in ("Folders", "Extensions"):
        match = re.search(rf"\bs_safeToDelete{kind}\s*=\s*\{{([^}}]*)\}}\s*;", code, re.IGNORECASE)
        if not match:
            return None
        defaults[kind] = [json.loads(value) for value in re.findall(r'"(?:[^"\\]|\\.)*"', match[1])]
    return defaults


parser = argparse.ArgumentParser()
parser.add_argument("--engine", required=True, type=Path, help="Unreal Engine's Engine directory")
parser.add_argument("--dotnet", default="dotnet", help="Path to a compatible .NET 10 SDK executable")
parser.add_argument("--runtime", default="linux-x64", choices=["linux-x64"])
parser.add_argument("--output", type=Path)
parser.add_argument("--artifacts-path", type=Path, help="Directory for intermediate build files")
args = parser.parse_args()
source = Path(__file__).resolve().parent
engine = args.engine.expanduser().resolve()
if not (engine / "Source/Programs/UnrealGameSync/UnrealGameSyncShared/UnrealGameSyncShared.csproj").is_file():
    parser.error("Matching UnrealGameSyncShared source was not found under --engine.")
output = (args.output or source / "runtime").resolve()
artifacts = (args.artifacts_path or source / "work" / "dotnet").resolve()
environment = dict(os.environ, DOTNET_CLI_TELEMETRY_OPTOUT="1")
publish_args = [args.dotnet, "publish", str(source / "bridge/UgsBridge.csproj"), f"-p:UEEngineRoot={engine}", "--artifacts-path", str(artifacts), "-r", args.runtime, "--self-contained", "true", "-o", str(output)]
if (cleanup_defaults := read_cleanup_defaults(engine)) is not None:
    artifacts.mkdir(parents=True, exist_ok=True)
    resource = artifacts / "ugs-cleanup-defaults.json"
    resource.write_text(json.dumps(cleanup_defaults), encoding="utf-8")
    publish_args.append(f"-p:UgsCleanupDefaults={resource}")
else:
    print("Windows UGS cleanup defaults were not found. The bridge will use project cleanup rules and empty-folder defaults.")
subprocess.run(publish_args, env=environment, check=True)
assets = json.loads((artifacts / "obj/UgsBridge/project.assets.json").read_text(encoding="utf-8"))
config = json.loads((output / "UgsBridge.runtimeconfig.json").read_text(encoding="utf-8"))
version = next(item["version"] for item in config["runtimeOptions"]["includedFrameworks"] if item["name"] == "Microsoft.NETCore.App")
for folder in assets["packageFolders"]:
    package = Path(folder) / "microsoft.netcore.app.runtime.linux-x64" / version
    if package.is_dir():
        for name in ("LICENSE.TXT", "THIRD-PARTY-NOTICES.TXT"): shutil.copy2(package / name, output / name)
        break
else: raise RuntimeError("Published runtime package license files could not be located.")
print(f"Linux runtime written to {output}. Engine source was read; build artifacts are under {artifacts}.")
