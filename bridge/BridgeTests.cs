using System.Text.Json;
using EpicGames.Core;
using UnrealGameSync;

namespace KubuntuUgs;

internal static class BridgeTests
{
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
        BaseArchiveChannel a = new PerforceArchiveChannel("A", "Editor", "//fixture/a.zip", null);
        BaseArchiveChannel b = new PerforceArchiveChannel("B", "Editor", "//fixture/b.zip", null);
        var preferred = BridgeSession.ChannelsByPreference(new[] { a, b }, new[] { new ArchiveSettings(true, "Editor", new[] { "B", "A" }) });
        Check(preferred.Count == 1 && preferred[0].Name == "B", "archive preference order selects one per type");
        Check(BridgeSession.ChannelsByPreference(new[] { a }, new[] { new ArchiveSettings(true, "Editor", Array.Empty<string>()) }).Single() == a, "empty archive preference falls back to available channel");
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
