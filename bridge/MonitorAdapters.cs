using EpicGames.Core;

namespace UnrealGameSync;

// PerforceMonitor only consumes RootDir from the GUI Workspace object. State
// mutation and update execution remain in Epic's shared core, not this adapter.
public sealed class Workspace
{
    public DirectoryReference RootDir { get; }
    public Workspace(DirectoryReference rootDir) { RootDir = rootDir; }
}

internal static class Program
{
    internal static void CaptureException(Exception error) => KubuntuUgs.BridgeHost.Emit("monitorError", new { message = error.Message });
}
