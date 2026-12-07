using System.Text.Json;
using EpicGames.Core;
using EpicGames.Perforce;
using UnrealGameSync;

namespace KubuntuUgs;

internal sealed record CleanupRules(string[] Folders, string[] Extensions)
{
    internal static readonly CleanupRules WindowsDefaults = LoadDefaults();

    static CleanupRules LoadDefaults()
    {
        using Stream? resource = typeof(CleanupRules).Assembly.GetManifestResourceStream("UgsCleanupDefaults.json");
        return resource == null ? new([], []) : JsonSerializer.Deserialize<CleanupRules>(resource) ?? new([], []);
    }

    internal static CleanupRules ForProject(ConfigFile config, string project, CleanupRules defaults)
    {
        IEnumerable<string> Extra(string key) => ConfigUtils.TryGetProjectSetting(config, project, key, out string? values)
            ? values.Split('\n', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries) : [];

        return new CleanupRules(
            defaults.Folders.Concat(Extra("SafeToDeleteFolders").Select(value => value.Replace('\\', '/').Trim('/')).Where(value => value.Length > 0).Select(value => $"/{value}/")).ToArray(),
            defaults.Extensions.Concat(Extra("SafeToDeleteExtensions")).ToArray());
    }

    internal bool IsSafeFolder(string relativePath) => Folders.Any(suffix => $"/{relativePath}/".EndsWith(suffix, StringComparison.OrdinalIgnoreCase));
    internal bool IsSafeFile(string fileName) => Extensions.Any(suffix => fileName.EndsWith(suffix, StringComparison.OrdinalIgnoreCase));
}

internal sealed partial class BridgeSession
{
    async Task<object> ScanCleanAsync(JsonElement request, CancellationToken cancellation)
    {
        ClearCleanPreview();
        ProjectInfo project = Context.ProjectInfo!;
        WorkspaceUpdateOptions options = WorkspaceUpdateContext.GetOptionsFromConfig(globals!.Global, Context.UserWorkspaceSettings!);
        ConfigFile config = perforce!.LatestProjectConfigFile;
        List<string> paths = WorkspaceUpdate.GetSyncPaths(project, options, ReadFilter(), ConfigUtils.GetAdditionalPathsToSync(config), ConfigUtils.GetBaseContentPaths(config, project.ProjectIdentifier));
        CleanupRules rules = CleanupRules.ForProject(config, project.ProjectIdentifier, CleanupRules.WindowsDefaults);
        FolderToClean root = new(new DirectoryInfo(project.LocalRootPath.FullName));
        using FindFoldersToCleanTask scanner = new(Context.PerforceClient!.Settings, root, project.ClientRootPath, paths, Log);
        await scanner.RunAsync(cancellation);
        string Relative(string path) => Path.GetRelativePath(project.LocalRootPath.FullName, path).Replace(Path.DirectorySeparatorChar, '/');

        int nextId = 0;
        CleanupNode NewNode(FileSystemInfo path, CleanupNode? parent = null, string? action = null, bool selected = false)
        {
            CleanupNode node = new((nextId++).ToString(System.Globalization.CultureInfo.InvariantCulture), path, parent, action, selected);
            cleanNodes.Add(node.Id, node);
            return node;
        }

        CleanupNode? Walk(FolderToClean folder, bool safeParent, CleanupNode? parent = null)
        {
            cancellation.ThrowIfCancellationRequested();
            if (folder != root && (IsCleanLink(folder._directory) || IsProtectedCleanupName(folder.Name))) return null;
            if (folder != root && folder._emptyLeaf)
                return folder._directory.Exists ? NewNode(folder._directory, parent, "emptyDirectory", true) : null;

            bool safeFolder = safeParent || (folder != root && rules.IsSafeFolder(Relative(folder._directory.FullName)));
            CleanupNode node = NewNode(folder._directory, parent);
            List<CleanupNode> children = [];
            node.Children = children;
            foreach (FileInfo file in folder._filesToSync)
            {
                // A writable tracked file may contain local edits on Linux, even without p4 edit.
                if (!IsCleanLink(file) && !IsProtectedCleanupName(file.Name)) children.Add(NewNode(file, node, "sync", !file.Exists));
            }
            foreach (FileInfo file in folder._filesToDelete)
            {
                if (!IsCleanLink(file) && !IsProtectedCleanupName(file.Name)) children.Add(NewNode(file, node, "delete", safeFolder || rules.IsSafeFile(file.Name)));
            }
            foreach (FolderToClean child in folder._nameToSubFolder.Values)
            {
                if (Walk(child, safeFolder, node) is CleanupNode display) children.Add(display);
            }
            if (folder == root) return node;
            if (children.Count > 0)
            {
                node.Prunable = folder._emptyAfterClean && folder._directory.Exists;
                return node;
            }
            cleanNodes.Remove(node.Id);
            return null;
        }

        CleanupNode tree = Walk(root, false)!;
        tree.Initialize();
        cleanTree = tree;
        cleanToken = Guid.NewGuid().ToString("N");
        if (Flag(request, "paged"))
            return new { token = cleanToken, root = tree.Id, total = tree.Total, selected = tree.Selected, page = tree.Page(0) };

        var candidates = cleanNodes.Values.Where(node => node.Action != null).Select(node => new
        {
            id = node.Id, action = node.Action, path = node.File.FullName, relativePath = Relative(node.File.FullName),
            selected = node.ByDefault, existing = node.Existing,
        });
        return new { token = cleanToken, candidates };
    }

    static bool IsProtectedCleanupName(string name) => name.Equals(".ugs", StringComparison.OrdinalIgnoreCase) || name.Equals(".git", StringComparison.OrdinalIgnoreCase);
    static bool IsCleanLink(FileSystemInfo path) => path.Exists ? (path.Attributes & FileAttributes.ReparsePoint) != 0 : path.LinkTarget != null;

    void ValidateCleanPath(string path)
    {
        string root = Path.GetFullPath(Context.ProjectInfo!.LocalRootPath.FullName).TrimEnd(Path.DirectorySeparatorChar) + Path.DirectorySeparatorChar;
        string full = Path.GetFullPath(path);
        if (!full.StartsWith(root, OperatingSystem.IsWindows() ? StringComparison.OrdinalIgnoreCase : StringComparison.Ordinal) || full == root.TrimEnd(Path.DirectorySeparatorChar)) throw new InvalidOperationException("Cleanup path is outside the workspace.");
        for (DirectoryInfo? parent = Directory.GetParent(full); parent != null && parent.FullName.Length >= root.Length; parent = parent.Parent)
            if (IsCleanLink(parent)) throw new InvalidOperationException("Cleanup cannot cross a symbolic link.");
    }

    async Task<object> ExecuteCleanAsync(JsonElement request, CancellationToken cancellation)
    {
        CleanupNode tree = CheckedCleanTree(request);
        using FileStream lease = new(Path.Combine(Context.UserWorkspaceSettings.RootDir.FullName, ".ugs", "kubuntu-update.lock"), FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None);
        List<FileInfo> sync = new(); List<FileInfo> delete = new(); List<DirectoryInfo> directories = new();
        List<OpenedRecord> opened = await Context.PerforceClient!.OpenedAsync(OpenedOptions.None, -1, null, null, -1, "//...", cancellation).ToListAsync(cancellation);
        string clientPrefix = Context.ProjectInfo.ClientRootPath.TrimEnd('/') + "/";
        HashSet<string> openPaths = new(OperatingSystem.IsWindows() ? StringComparer.OrdinalIgnoreCase : StringComparer.Ordinal);
        foreach (OpenedRecord record in opened)
            if (record.ClientFile.StartsWith(clientPrefix, StringComparison.OrdinalIgnoreCase)) openPaths.Add(Path.GetFullPath(Path.Combine(Context.ProjectInfo.LocalRootPath.FullName, PerforceUtils.UnescapePath(record.ClientFile)[clientPrefix.Length..].Replace('/', Path.DirectorySeparatorChar))));
        IEnumerable<CleanupNode> selection = Flag(request, "useSelection") ? tree.SelectedNodes() : Strings(request, "ids").Distinct(StringComparer.Ordinal).Select(GetCleanupNode);
        foreach (CleanupNode candidate in selection)
        {
            string path = candidate.File.FullName;
            ValidateCleanPath(path);
            if (candidate.Action is "sync" or "delete")
            {
                FileInfo current = new(path);
                if (current.Exists != candidate.Existing || (current.Exists && (current.Length, current.LastWriteTimeUtc.Ticks) != candidate.Fingerprint))
                    throw new InvalidOperationException("A cleanup file changed after the preview. Scan again.");
            }
            if (openPaths.Contains(Path.GetFullPath(path))) throw new InvalidOperationException("A cleanup candidate was opened in Perforce after the preview. Scan again.");
            if (IsCleanLink(new FileInfo(path))) throw new InvalidOperationException("A cleanup candidate became a symbolic link. Scan again.");
            if (candidate.Action == "sync") sync.Add(new FileInfo(path));
            else if (candidate.Action == "delete") delete.Add(new FileInfo(path));
            else if (candidate.Action == "emptyDirectory" || candidate.Prunable) directories.Add(new DirectoryInfo(path));
        }
        ClearCleanPreview();
        if (sync.Count + delete.Count + directories.Count == 0) return new { completed = true, synced = 0, deleted = 0, removedFolders = 0 };
        // Check directories after selected files are processed. A directory can
        // only be removed if it is still empty at that point.
        await DeleteFilesTask.RunAsync(Context.PerforceClient!.Settings, sync, delete, new(), Log, cancellation);
        int removedFolders = 0;
        foreach (DirectoryInfo folder in directories.OrderByDescending(folder => folder.FullName.Length))
        {
            ValidateCleanPath(folder.FullName);
            if (!IsCleanLink(folder) && folder.Exists && !folder.EnumerateFileSystemInfos().Any())
            {
                folder.Delete(false);
                removedFolders++;
            }
        }
        Context.WorkspaceState!.Modify(state => { state.LastSyncEditorArchive = "0"; state.StreamSwitched = false; });
        return new { completed = true, synced = sync.Count, deleted = delete.Count, removedFolders };
    }

    object SdkInformation()
    {
        List<string> entries = new();
        ConfigUtils.GetProjectSettings(perforce!.LatestProjectConfigFile, Context.ProjectInfo!.ProjectIdentifier, "SdkInfo", entries);
        Dictionary<string, string> variables = ConfigUtils.GetWorkspaceVariables(Context.ProjectInfo!, Context.WorkspaceState!.Current.CurrentChangeNumber, Context.WorkspaceState.Current.CurrentCodeChangeNumber, null, perforce.LatestProjectConfigFile, Context.PerforceClient!.Settings);
        List<object> items = new();
        Dictionary<string, ConfigObject> definitions = new();
        foreach (string entry in entries)
        {
            ConfigObject value = new(entry); string id = value.GetValue("UniqueId", Guid.NewGuid().ToString());
            if (definitions.TryGetValue(id, out ConfigObject? existing)) existing.AddOverrides(value, null); else definitions[id] = value;
        }
        foreach (ConfigObject value in definitions.Values)
        {
            List<object> actions = new();
            foreach (string key in value.GetKeys())
            {
                string raw = value.GetValue(key, "");
                if (raw.StartsWith('('))
                {
                    ConfigObject action = new(raw);
                    string program = Utility.ExpandVariables(action.GetValue("Program", ""), variables);
                    string arguments = Utility.ExpandVariables(action.GetValue("Args", ""), variables);
                    if (program.Length > 0 && !program.Contains("$(") && !arguments.Contains("$(")) actions.Add(new { name = key, program, arguments, browse = false });
                }
                else if (key is "Install" or "Browse")
                {
                    string expanded = Utility.ExpandVariables(raw, variables);
                    if (!expanded.Contains("$(")) actions.Add(new { name = key, program = expanded, arguments = "", browse = key == "Browse" });
                    if (key == "Install" && !value.GetKeys().Contains("Browse")) actions.Add(new { name = "Browse", program = Path.GetDirectoryName(expanded) ?? "", arguments = "", browse = true });
                }
            }
            items.Add(new { category = value.GetValue("Category", "Other"), description = value.GetValue("Description", ""), actions });
        }
        return new { items, variables };
    }
}
