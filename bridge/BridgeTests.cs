using System.Text.Json;
using EpicGames.Core;
using EpicGames.Perforce;
using Microsoft.Extensions.Logging;
using UnrealGameSync;

namespace KubuntuUgs;

internal static class BridgeTests
{
    sealed class FixtureArchive(string key) : IArchive
    {
        public string Key { get; } = key;
        public bool? RemoveOldBinaries => null;
        public Task<bool> DownloadAsync(IPerforceConnection perforce, DirectoryReference localRootPath, FileReference manifestFileName, ILogger logger, ProgressValue progress, CancellationToken cancellationToken) => throw new NotSupportedException();
    }

    internal static int Run()
    {
        int count = 0;
        void Check(bool condition, string name) { if (!condition) throw new InvalidOperationException("Failed: " + name); count++; }
        FilterSettings global = new() { AllProjects = true };
        FilterSettings workspace = new() { AllProjects = false };
        GlobalSettings settings = new() { Filter = global, AutoResolveConflicts = true };
        UserWorkspaceSettings user = new() { Filter = workspace };
        WorkspaceUpdateOptions options = WorkspaceUpdateContext.GetOptionsFromConfig(settings, user);
        Check(!options.HasFlag(WorkspaceUpdateOptions.SyncAllProjects), "workspace filter overrides global");
        Check(options.HasFlag(WorkspaceUpdateOptions.AutoResolveChanges), "auto resolve retained");
        ConfigObject stepObject = new("(UniqueId=\"09ab387b-d8f8-4a77-a623-d8665e699c67\",Type=\"Compile\",Target=\"GameEditor\",Platform=\"Linux\",Configuration=\"DebugGame\")");
        BuildStep step = new(stepObject);
        Check(step.IsValid() && step.Platform == "Linux" && step.Configuration == "DebugGame", "Linux build step conversion");
        Check(new BuildStep(step.ToConfigObject()).UniqueId == step.UniqueId, "build step round trip");
        Check(LatestChangeType.LatestGoodChange().Good && LatestChangeType.LatestStarredChange().Starred, "shared latest-change policy");
        JsonElement json = JsonSerializer.SerializeToElement(new WorkspaceState { CurrentChangeNumber = 123, LastBuiltChangeNumber = 120 }, BridgeHost.Json);
        Check(json.GetProperty("CurrentChangeNumber").GetInt32() == 123, "authoritative state serialization");
        ConfigFile colors = new();
        colors.Parse(new[]
        {
            "[Default]", "StatusPanelColor=#abc",
            "[//Fixture/Main]", "StatusPanelColor=LightBlue",
            "[//Fixture/Main/Game/Game.uproject]", "StatusPanelColor=#FFFFFF",
            "[//Fixture/Broken]", "StatusPanelColor=invalid"
        });
        Check(BridgeSession.ReadStatusPanelColors(colors, "//Fixture/Main/Game/Game.uproject") == ("#FFFFFF", "#000000"), "project header takes priority and inverts lightness for dark theme");
        Check(BridgeSession.ReadStatusPanelColors(colors, "//Fixture/Main/Other.uproject").Light == "#ADD8E6", "project header inherits the stream color");
        Check(BridgeSession.ReadStatusPanelColors(colors, "//Fixture/Other/Game.uproject").Light == "#AABBCC", "project header inherits the default color");
        Check(BridgeSession.ReadStatusPanelColors(colors, "//Fixture/Broken/Game.uproject") == (null, null), "invalid project header color leaves the theme intact");
        ConfigFile messages = new();
        messages.Parse(new[]
        {
            "[Default]", "Message=Default notice",
            "[//Fixture/Main]", "Message=Main **notice**",
            "[//Fixture/Main/Game/Game.uproject]", "Message=Project notice",
            "[//Fixture/Release]", "Message=Release notice", "CloudArchivesProjectOverride=//Archives/Published",
            "[//Fixture/Release/Fallback.uproject]", "CloudArchivesProjectOverride=//Archives/Blank",
            "[//Archives/Published]", "Message=Archived release notice",
            "[//Archives/Blank]", "Message="
        });
        Check(BridgeSession.ReadStatusPanelMessage(messages, "//Fixture/Main/Game/Game.uproject") == "Project notice", "project branch message takes priority");
        Check(BridgeSession.ReadStatusPanelMessage(messages, "//Fixture/Main/Other.uproject") == "Main **notice**", "branch message inherits the stream and preserves Markdown");
        Check(BridgeSession.ReadStatusPanelMessage(messages, "//Fixture/Other/Game.uproject") == "Default notice", "branch message inherits the default notice");
        Check(BridgeSession.ReadStatusPanelMessage(messages, "//Fixture/Release/Game.uproject") == "Archived release notice", "archive project override selects its message");
        Check(BridgeSession.ReadStatusPanelMessage(messages, "//Fixture/Release/Fallback.uproject") == "Release notice", "empty archive project message falls back to the branch notice");
        Check(BridgeSession.ReadStatusPanelMessage(new ConfigFile(), "//Fixture/Main/Game.uproject") == null, "absent branch message remains hidden");
        ConfigFile cleanup = new();
        cleanup.Parse(new[]
        {
            "[Default]", "SafeToDeleteFolders=Scratch", "SafeToDeleteExtensions=.tmp",
            "[//Fixture/Main]", "SafeToDeleteFolders= /Custom\\Generated/ ", "SafeToDeleteExtensions=.generated.dat"
        });
        CleanupRules fixtureDefaults = new(["/Intermediate/"], [".pdb"]);
        CleanupRules mainRules = CleanupRules.ForProject(cleanup, "//Fixture/Main/Game/Game.uproject", fixtureDefaults);
        Check(mainRules.IsSafeFolder("Game/INTERMEDIATE") && mainRules.IsSafeFolder("Game/Custom/Generated"), "cleanup combines built-in and stream folder rules");
        Check(!mainRules.IsSafeFolder("Game/MyIntermediate") && !mainRules.IsSafeFolder("Game/Scratch"), "cleanup folder matching uses path boundaries and stream settings take priority");
        Check(mainRules.IsSafeFile("Editor.PDB") && mainRules.IsSafeFile("Asset.generated.dat") && !mainRules.IsSafeFile("Notes.txt"), "cleanup combines extension rules and leaves unknown files unchecked");
        Check(CleanupRules.ForProject(cleanup, "//Fixture/Other/Game.uproject", fixtureDefaults).IsSafeFile("Project.tmp"), "cleanup uses default project extensions when no stream setting exists");
        if (typeof(CleanupRules).Assembly.GetManifestResourceInfo("UgsCleanupDefaults.json") != null)
            Check(CleanupRules.WindowsDefaults.Folders.Length > 0 && CleanupRules.WindowsDefaults.Extensions.Length > 0, "cleanup defaults are loaded from the local engine build");
        string fixtureDirectory = Path.Combine(Path.GetTempPath(), Guid.NewGuid().ToString("N"));
        CleanupNode cleanupRoot = new("root", new DirectoryInfo(fixtureDirectory)) { Children = [] };
        CleanupNode group = new("group", new DirectoryInfo(Path.Combine(fixtureDirectory, "Group")), cleanupRoot) { Children = [], Prunable = true };
        group.Children.Add(new CleanupNode("local", new FileInfo(Path.Combine(fixtureDirectory, "Group", "Local.txt")), group, "delete"));
        group.Children.Add(new CleanupNode("generated", new FileInfo(Path.Combine(fixtureDirectory, "Group", "Build.pdb")), group, "delete", true));
        cleanupRoot.Children.Add(group);
        for (int index = 0; index < 110; index++)
            cleanupRoot.Children.Add(new CleanupNode(index.ToString(), new FileInfo(Path.Combine(fixtureDirectory, $"File{index}.txt")), cleanupRoot, "sync", true));
        cleanupRoot.Initialize();
        JsonElement firstPage = JsonSerializer.SerializeToElement(cleanupRoot.Page(0), BridgeHost.Json);
        Check(firstPage.GetProperty("entries").GetArrayLength() == 100 && firstPage.GetProperty("next").GetInt32() == 100, "cleanup preview caps the page size");
        Check(cleanupRoot.Selected == 111 && !cleanupRoot.SelectedNodes().Contains(group), "partial folders are excluded from directory removal");
        Check(group.Toggle(true).Single() == cleanupRoot && cleanupRoot.Selected == 112 && cleanupRoot.SelectedNodes().Contains(group), "checking a folder selects its leaves and eligible empty directory");
        cleanupRoot.Apply(CleanupPreset.Missing);
        Check(cleanupRoot.Selected == 110 && group.Selected == 0, "missing-file preset excludes folder deletions");
        BaseArchiveChannel a = new PerforceArchiveChannel("A", "Editor", "//fixture/a.zip", null);
        BaseArchiveChannel b = new PerforceArchiveChannel("B", "Editor", "//fixture/b.zip", null);
        var preferred = BridgeSession.ChannelsByPreference(new[] { a, b }, new[] { new ArchiveSettings(true, "Editor", new[] { "B", "A" }) });
        Check(preferred.Count == 1 && preferred[0].Name == "B", "archive preference order selects one per type");
        Check(BridgeSession.ChannelsByPreference(new[] { a }, new[] { new ArchiveSettings(true, "Editor", Array.Empty<string>()) }).Single() == a, "empty archive preference falls back to available channel");
        IArchive published = new FixtureArchive("archive-100");
        a.ChangeNumberToArchive.Add(100, published);
        List<int> history = [100, 101, 102, 103];
        static bool ContentOnly(int number) => number is 101 or 103;
        Check(BridgeSession.FindArchiveForChange(a, 101, history, ContentOnly) == published, "content change can use compatible earlier binaries");
        Check(BridgeSession.FindArchiveForChange(a, 103, history, ContentOnly) == null, "a newer code change breaks binary compatibility");
        Check(BridgeSession.FindArchiveForChange(b, 101, history, ContentOnly) == null, "an archive channel with no revisions has no compatible builds");
        Check(BridgeSession.NeedsEarlierSyncApproval(101, 103, -1, -1), "sync before the latest submission needs approval");
        Check(!BridgeSession.NeedsEarlierSyncApproval(101, 103, 101, 103), "approval applies to the reviewed sync target and submission");
        Check(BridgeSession.NeedsEarlierSyncApproval(101, 104, 101, 103), "a new submission invalidates approval");
        Check(BridgeSession.NeedsEarlierSyncApproval(100, 103, 101, 103), "a different sync target invalidates approval");
        IssueData issue = new() { Owner = null!, Notify = true, CreatedAt = DateTime.UtcNow.AddMinutes(-30), RetrievedAt = DateTime.UtcNow };
        Check(BridgeSession.CalculateIssueAlert(issue, "tester", true, 5, 5, 20) == (IssueAlertReason.Normal | IssueAlertReason.UnassignedTimer | IssueAlertReason.UnresolvedTimer), "unassigned issue timer rules");
        issue.Owner = "Tester";
        Check(BridgeSession.CalculateIssueAlert(issue, "tester", false, 5, 5, 20) == IssueAlertReason.Owner, "own nomination is independent of project timer filter");
        issue.FixChange = 123;
        Check(BridgeSession.CalculateIssueAlert(issue, "tester", true, 5, 5, 20) == 0, "fixed issue retires alerts");
        using (Microsoft.Data.Sqlite.SqliteConnection sqlite = new("Data Source=:memory:"))
        {
            sqlite.Open(); using var command = sqlite.CreateCommand(); command.CommandText = "select sqlite_version()";
            Check(Version.Parse((string)command.ExecuteScalar()!) >= new Version(3, 50, 2), "patched native SQLite runtime");
        }
        if (OperatingSystem.IsLinux())
        {
            nint native = System.Runtime.InteropServices.NativeLibrary.Load(Path.Combine(AppContext.BaseDirectory, "EpicGames.Perforce.Native.so"));
            System.Runtime.InteropServices.NativeLibrary.Free(native);
            Check(true, "native Linux Perforce library and dependencies load");
        }
        BridgeHost.Emit("result", new { passed = count, core = typeof(WorkspaceUpdate).Assembly.FullName, platform = System.Runtime.InteropServices.RuntimeInformation.OSDescription });
        return 0;
    }
}
