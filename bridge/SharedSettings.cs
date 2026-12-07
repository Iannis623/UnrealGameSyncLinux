using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using EpicGames.Core;
using UnrealGameSync;
using EpicGames.Perforce;

namespace KubuntuUgs;

internal sealed partial class BridgeSession
{
    string globalFingerprint = "";

    UserSettings ReadDesktopSettings(DirectoryReference directory)
    {
        FileReference coreFile = FileReference.Combine(directory, "Global.json");
        if (FileReference.Exists(coreFile))
        {
            GlobalSettings saved = Utility.LoadJson<GlobalSettings>(coreFile);
            if (saved.Perforce == null || saved.Filter == null) throw new InvalidDataException("Global UGS settings contain an invalid Perforce/filter object; the file was preserved.");
        }
        FileReference ini = FileReference.Combine(directory, "UnrealGameSyncV2.ini");
        if (!FileReference.Exists(ini)) ini = FileReference.Combine(directory, "UnrealGameSync.ini");
        if (FileReference.Exists(ini) && !new ConfigFile().TryLoad(ini, Log)) throw new InvalidDataException("UGS desktop settings could not be read; the file was preserved.");
        UserSettings settings = UserSettings.Create(directory, Log);
        // ProgramApplicationContext owns this migration in Windows UGS. Without
        // it, every reload repeats legacy argument/default-thread migrations.
        if (settings.Version < UserSettingsVersion.Latest)
        {
            if (settings.Version < UserSettingsVersion.DefaultServerSettings)
            {
                UserSelectedProjectSettings Upgrade(UserSelectedProjectSettings project) => (project.ServerAndPort == null || String.Equals(project.ServerAndPort, PerforceSettings.Default.ServerAndPort, StringComparison.OrdinalIgnoreCase)) && (project.UserName == null || String.Equals(project.UserName, PerforceSettings.Default.UserName, StringComparison.OrdinalIgnoreCase)) ? new(null, null, project.Type, project.ClientPath, project.LocalPath) : project;
                for (int index = 0; index < settings.OpenProjects.Count; index++) settings.OpenProjects[index] = Upgrade(settings.OpenProjects[index]);
                for (int index = 0; index < settings.RecentProjects.Count; index++) settings.RecentProjects[index] = Upgrade(settings.RecentProjects[index]);
            }
            settings.Version = UserSettingsVersion.Latest;
            if (!settings.Save(Log)) throw new IOException("UGS settings migration could not be saved.");
        }
        return settings;
    }

    string GlobalFingerprint()
    {
        using IncrementalHash hash = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
        foreach (string file in new[] { globals!.File.FullName, Path.Combine(globals.File.Directory.FullName, "UnrealGameSyncV2.ini"), Context.UserWorkspaceSettings.ConfigFile.FullName, Context.UserProjectSettings.ConfigFile.FullName })
        {
            hash.AppendData(Encoding.UTF8.GetBytes(file));
            if (File.Exists(file)) hash.AppendData(File.ReadAllBytes(file));
        }
        return Convert.ToHexString(hash.GetHashAndReset());
    }

    sealed class SettingsLocks : IDisposable
    {
        readonly List<FileStream> files = new();
        public SettingsLocks(IEnumerable<string> paths)
        {
            try { foreach (string path in paths.Distinct().Order(StringComparer.Ordinal)) files.Add(new(path, FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None)); }
            catch { Dispose(); throw; }
        }
        public void Dispose() { foreach (FileStream file in files.AsEnumerable().Reverse()) file.Dispose(); files.Clear(); }
    }

    IDisposable SettingsLease() => new SettingsLocks(new[] { Path.Combine(globals!.File.Directory.FullName, "kubuntu-settings.lock"), Path.Combine(Context.UserWorkspaceSettings.ConfigFile.Directory.FullName, "kubuntu-settings.lock") });
    internal static IDisposable AcquireCliSettingsLease(string[] args, FileStream? workspaceLease)
    {
        if (!new[] { "init", "switch", "config", "filter", "sync", "build" }.Contains(args.FirstOrDefault(), StringComparer.OrdinalIgnoreCase)) return new SettingsLocks(Array.Empty<string>());
        string globalDirectory = OperatingSystem.IsWindows() ? Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "UnrealGameSync") : Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), ".config", "UnrealGameSync");
        Directory.CreateDirectory(globalDirectory);
        List<string> paths = new() { Path.Combine(globalDirectory, "kubuntu-settings.lock") };
        if (workspaceLease != null) paths.Add(Path.Combine(Path.GetDirectoryName(workspaceLease.Name)!, "kubuntu-settings.lock"));
        return new SettingsLocks(paths);
    }

    void RefreshGlobals()
    {
        if (globals == null || context == null) return;
        using IDisposable lease = SettingsLease();
        RefreshSettingsLocked();
    }

    void RefreshSettingsLocked()
    {
        if (globals == null || context == null) return;
        string fingerprint = GlobalFingerprint();
        if (fingerprint == globalFingerprint) return;
        if (File.Exists(globals.File.FullName))
        {
            using JsonDocument validation = JsonDocument.Parse(File.ReadAllBytes(globals.File.FullName), new JsonDocumentOptions { AllowTrailingCommas = true, CommentHandling = JsonCommentHandling.Skip });
            if (validation.RootElement.ValueKind != JsonValueKind.Object) throw new InvalidDataException("Global UGS settings are invalid; fix them before syncing.");
        }
        UserSettings fresh = ReadDesktopSettings(globals.File.Directory);
        if (!UserWorkspaceSettings.TryLoad(Context.UserWorkspaceSettings.RootDir, out UserWorkspaceSettings? workspace)) throw new InvalidDataException("Workspace UGS settings are missing or invalid; reopen the project after fixing them.");
        if (!UserProjectSettings.TryLoad(Context.UserProjectSettings.ConfigFile, out UserProjectSettings? project)) throw new InvalidDataException("Project UGS settings are missing or invalid; reopen the project after fixing them.");
        UserWorkspaceSettings previous = Context.UserWorkspaceSettings;
        if (workspace.ClientProjectPath != previous.ClientProjectPath || workspace.ServerAndPort != previous.ServerAndPort || workspace.UserName != previous.UserName)
        {
            needsReopen = true;
            throw new InvalidOperationException("This workspace's active project or connection changed in another process. Reopen it before continuing.");
        }
        workspace.LocalProjectPath = previous.LocalProjectPath;
        Context.ReplaceSettings(workspace, project);
        tools?.Dispose();
        globals = fresh;
        tools = new ToolUpdateMonitor(Context.PerforceClient.Settings, globals.File.Directory, fresh, Log, provider!);
        globalFingerprint = GlobalFingerprint();
    }
}
