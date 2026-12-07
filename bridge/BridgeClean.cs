using System.Text.Json;
using EpicGames.Core;
using EpicGames.Perforce;
using UnrealGameSync;

namespace KubuntuUgs;

internal sealed partial class BridgeSession
{
    Dictionary<string, (string action, string path, bool existed, long length, long modified)> cleanCandidates = new();
    string cleanToken = "";

    async Task<object> ScanCleanAsync(CancellationToken cancellation)
    {
        cleanCandidates.Clear(); cleanToken = Guid.NewGuid().ToString("N");
        ProjectInfo project = Context.ProjectInfo!;
        WorkspaceUpdateOptions options = WorkspaceUpdateContext.GetOptionsFromConfig(globals!.Global, Context.UserWorkspaceSettings!);
        ConfigFile config = perforce!.LatestProjectConfigFile;
        List<string> paths = WorkspaceUpdate.GetSyncPaths(project, options, ReadFilter(), ConfigUtils.GetAdditionalPathsToSync(config), ConfigUtils.GetBaseContentPaths(config, project.ProjectIdentifier));
        FolderToClean root = new(new DirectoryInfo(project.LocalRootPath.FullName));
        using FindFoldersToCleanTask scanner = new(Context.PerforceClient!.Settings, root, project.ClientRootPath, paths, Log);
        await scanner.RunAsync(cancellation);
        List<object> rows = new();
        void Add(string action, string path, bool selected)
        {
            ValidateCleanPath(path);
            string relative = Path.GetRelativePath(project.LocalRootPath.FullName, path).Replace('\\', '/');
            if (relative.StartsWith(".ugs/", StringComparison.OrdinalIgnoreCase)) return;
            string id = Guid.NewGuid().ToString("N");
            FileInfo info = new(path);
            cleanCandidates[id] = (action, path, info.Exists, info.Exists ? info.Length : 0, info.Exists ? info.LastWriteTimeUtc.Ticks : 0);
            rows.Add(new { id, action, path, selected });
        }
        void Walk(FolderToClean folder)
        {
            if ((folder._directory.Attributes & FileAttributes.ReparsePoint) != 0) return;
            foreach (FileInfo file in folder._filesToSync) Add("sync", file.FullName, true);
            // Deleting local files or directories is always an explicit choice.
            foreach (FileInfo file in folder._filesToDelete)
            {
                if ((file.Attributes & FileAttributes.ReparsePoint) == 0) Add("delete", file.FullName, false);
            }
            foreach (FolderToClean child in folder._nameToSubFolder.Values) Walk(child);
            if (folder._emptyLeaf && folder != root) Add("emptyDirectory", folder._directory.FullName, false);
        }
        Walk(root);
        return new { token = cleanToken, candidates = rows };
    }

    void ValidateCleanPath(string path)
    {
        string root = Path.GetFullPath(Context.ProjectInfo!.LocalRootPath.FullName).TrimEnd(Path.DirectorySeparatorChar) + Path.DirectorySeparatorChar;
        string full = Path.GetFullPath(path);
        if (!full.StartsWith(root, OperatingSystem.IsWindows() ? StringComparison.OrdinalIgnoreCase : StringComparison.Ordinal) || full == root.TrimEnd(Path.DirectorySeparatorChar)) throw new InvalidOperationException("Cleanup path is outside the workspace.");
        for (DirectoryInfo? parent = Directory.GetParent(full); parent != null && parent.FullName.Length >= root.Length; parent = parent.Parent)
            if ((parent.Attributes & FileAttributes.ReparsePoint) != 0) throw new InvalidOperationException("Cleanup cannot cross a symbolic link.");
    }

    async Task<object> ExecuteCleanAsync(JsonElement request, CancellationToken cancellation)
    {
        if (Text(request, "token") != cleanToken || cleanToken.Length == 0) throw new InvalidOperationException("Cleanup preview expired. Scan again.");
        using FileStream lease = new(Path.Combine(Context.UserWorkspaceSettings.RootDir.FullName, ".ugs", "kubuntu-update.lock"), FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None);
        List<FileInfo> sync = new(); List<FileInfo> delete = new(); List<DirectoryInfo> directories = new();
        List<OpenedRecord> opened = await Context.PerforceClient!.OpenedAsync(OpenedOptions.None, -1, null, null, -1, "//...", cancellation).ToListAsync(cancellation);
        string clientPrefix = Context.ProjectInfo.ClientRootPath.TrimEnd('/') + "/";
        HashSet<string> openPaths = new(OperatingSystem.IsWindows() ? StringComparer.OrdinalIgnoreCase : StringComparer.Ordinal);
        foreach (OpenedRecord record in opened)
            if (record.ClientFile.StartsWith(clientPrefix, StringComparison.OrdinalIgnoreCase)) openPaths.Add(Path.GetFullPath(Path.Combine(Context.ProjectInfo.LocalRootPath.FullName, PerforceUtils.UnescapePath(record.ClientFile)[clientPrefix.Length..].Replace('/', Path.DirectorySeparatorChar))));
        foreach (string id in Strings(request, "ids"))
        {
            if (!cleanCandidates.TryGetValue(id, out var candidate)) throw new InvalidOperationException("Unknown cleanup candidate.");
            ValidateCleanPath(candidate.path);
            if (candidate.action is "sync" or "delete")
            {
                FileInfo current = new(candidate.path);
                if (current.Exists != candidate.existed || current.Exists && (current.Length != candidate.length || current.LastWriteTimeUtc.Ticks != candidate.modified)) throw new InvalidOperationException("A cleanup file changed after the preview. Scan again.");
            }
            if (openPaths.Contains(Path.GetFullPath(candidate.path))) throw new InvalidOperationException("A cleanup candidate was opened in Perforce after the preview. Scan again.");
            if (File.Exists(candidate.path) && (File.GetAttributes(candidate.path) & FileAttributes.ReparsePoint) != 0) throw new InvalidOperationException("A cleanup candidate became a symbolic link. Scan again.");
            if (candidate.action == "sync") sync.Add(new FileInfo(candidate.path));
            else if (candidate.action == "delete") delete.Add(new FileInfo(candidate.path));
            else directories.Add(new DirectoryInfo(candidate.path));
        }
        // DeleteFilesTask recursively removes directories; restrict this adapter to
        // revalidated empty leaves, then remove them non-recursively ourselves.
        await DeleteFilesTask.RunAsync(Context.PerforceClient!.Settings, sync, delete, new(), Log, cancellation);
        foreach (DirectoryInfo folder in directories.OrderByDescending(folder => folder.FullName.Length))
        {
            ValidateCleanPath(folder.FullName);
            if (folder.Exists && !folder.EnumerateFileSystemInfos().Any()) folder.Delete(false);
        }
        cleanCandidates.Clear(); cleanToken = "";
        Context.WorkspaceState!.Modify(state => { state.LastSyncEditorArchive = "0"; state.StreamSwitched = false; });
        return new { completed = true, synced = sync.Count, deleted = delete.Count };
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
