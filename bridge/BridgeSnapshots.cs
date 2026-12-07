using System.Text.Json;
using EpicGames.ProjectStore;
using UnrealGameSync;

namespace KubuntuUgs;

internal sealed partial class BridgeSession
{
    async Task<object> SnapshotPlatformsAsync(JsonElement request, CancellationToken cancellation)
    {
        string host = perforce!.LatestProjectConfigFile.GetValue("CloudStorage.Host", DesktopSettings.SnapshotHost);
        string ns = perforce.LatestProjectConfigFile.GetValue("CloudStorage.Namespace", DesktopSettings.SnapshotNamespace);
        if (String.IsNullOrEmpty(host) || String.IsNullOrEmpty(ns) || Context.ProjectInfo.StreamName == null) throw new InvalidOperationException("Snapshot import requires CloudStorage Host/Namespace and a stream workspace. Configure the project's UnrealGameSync.ini first.");
        UnrealCloudDDCBuildIndex index = await UnrealCloudDDCBuildIndex.CreateBuildIndexAsync(host, ns, (_, _) => { }, Flag(request, "interactive")).WaitAsync(cancellation);
        var platforms = index.GetAvailablePlatforms(Context.ProjectInfo.StreamName, Context.ProjectInfo.LocalFileName.GetFileNameWithoutAnyExtensions()).Select(cook =>
        {
            string runtime = cook.EndsWith("client", StringComparison.OrdinalIgnoreCase) ? "client" : cook.EndsWith("server", StringComparison.OrdinalIgnoreCase) ? "server" : "game";
            string platform = cook.Replace(runtime, "", StringComparison.OrdinalIgnoreCase);
            return new { Platform = platform, Runtime = runtime, selected = DesktopSettings.Snapshots.Any(value => value.Platform == platform && value.Runtime == runtime) };
        }).ToArray();
        return new { host, ns, platforms };
    }
}
