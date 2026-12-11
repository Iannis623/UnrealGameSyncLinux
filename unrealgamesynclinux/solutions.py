"""Find existing IDE files produced by UnrealBuildTool."""

from pathlib import Path, PureWindowsPath


IDE_FILE_EXTENSIONS = (".sln", ".slnf", ".slnx", ".code-workspace")


def generated_solutions(snapshot: dict) -> list[Path]:
    root = Path(snapshot["rootDirectory"]).resolve() if snapshot.get("rootDirectory") else None
    project = Path(snapshot["projectFile"]) if snapshot.get("projectFile") else None
    project_directory = project.parent if project else None
    if snapshot.get("projectDirectory"):
        project_directory = Path(snapshot["projectDirectory"])
    folders = list(dict.fromkeys(folder.resolve() for folder in (root, project_directory) if folder))
    solutions: dict[Path, None] = {}

    def add(candidate: Path):
        try:
            path = candidate.resolve()
            if any(path.is_relative_to(folder) for folder in folders) and path.is_file():
                solutions[path] = None
        except (OSError, RuntimeError):
            pass

    def add_variants(stem: Path):
        for extension in IDE_FILE_EXTENSIONS:
            add(stem.with_name(stem.name + extension))

    intermediate = root / "Engine/Intermediate/ProjectFiles" if root else None
    if intermediate:
        for marker in ("PrimaryProjectPath.txt", "PrimaryProjectName.txt", "MasterProjectName.txt"):
            try:
                value = (intermediate / marker).read_text(encoding="utf-8-sig").strip()
            except (OSError, UnicodeError):
                continue
            if value and "\x00" not in value and "\n" not in value and not PureWindowsPath(value).drive:
                path = root / value
                if path.name and path.name != "..":
                    add_variants(path)
                    if path.suffix.casefold() in IDE_FILE_EXTENSIONS:
                        add(path)

    if project and project.suffix.casefold() == ".uproject":
        add_variants(project.with_suffix(""))
        if root:
            add_variants(root / project.stem)
    if root:
        for name in ("UE5", "UE4"):
            add_variants(root / name)

    search_folders = folders.copy()
    if intermediate:
        search_folders.append(intermediate)
    if project_directory:
        search_folders.append(project_directory / "Intermediate/ProjectFiles")
    for folder in dict.fromkeys(search_folders):
        try:
            candidates = sorted(folder.iterdir(), key=lambda path: (path.name.casefold(), path.name))
        except OSError:
            continue
        for path in candidates:
            if path.suffix.casefold() in IDE_FILE_EXTENSIONS:
                add(path)

    return list(solutions)
