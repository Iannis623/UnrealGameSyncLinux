using System.Text.Json;
using EpicGames.Core;
using UnrealGameSync;

namespace KubuntuUgs;

internal sealed partial class BridgeSession
{
    FileStream ToolsLease() => new(Path.Combine(globals!.File.Directory.FullName, "kubuntu-tools.lock"), FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None);
    async Task<object> ToolLinkAsync(JsonElement request, CancellationToken cancellation)
    {
        using FileStream lease = ToolsLease();
        await tools!.GetDataFromBackendAsync(); cancellation.ThrowIfCancellationRequested();
        ToolInfo tool = tools.GetTools().FirstOrDefault(tool => tool.Name == Text(request, "name")) ?? throw new InvalidOperationException("Unknown configured tool.");
        ToolLink link = tool.Settings.StatusPanelLinks.FirstOrDefault(link => link.Label == Text(request, "label")) ?? throw new InvalidOperationException("Unknown tool link.");
        DirectoryReference directory = tools.GetToolPath(tool.Name) ?? throw new InvalidOperationException("Install the tool first.");
        return BuildToolLinkPlan(link, directory);
    }

    object BuildToolLinkPlan(ToolLink link, DirectoryReference directory)
    {
        ConfigUtils.TryReadEditorReceipt(Context.ProjectInfo, ConfigUtils.GetEditorReceiptFile(Context.ProjectInfo, perforce!.LatestProjectConfigFile, EffectiveBuildConfig()), out TargetReceipt? receipt);
        Dictionary<string, string> variables = ConfigUtils.GetWorkspaceVariables(Context.ProjectInfo, Context.WorkspaceState.Current.CurrentChangeNumber, Context.WorkspaceState.Current.CurrentCodeChangeNumber, receipt, perforce.LatestProjectConfigFile, Context.PerforceClient.Settings);
        variables["ToolDir"] = directory.FullName;
        return new { name = link.Label, program = Utility.ExpandVariables(link.FileName, variables), arguments = Utility.ExpandVariables(link.Arguments ?? "", variables), directory = Utility.ExpandVariables(link.WorkingDir ?? directory.FullName, variables) };
    }

    async Task<object> ToolsAsync(JsonElement request, CancellationToken cancellation)
    {
        using FileStream toolsLease = ToolsLease();
        if (tools == null) throw new InvalidOperationException("Open a project before managing its tools.");
        await tools.GetDataFromBackendAsync();
        if (request.TryGetProperty("enabled", out _))
        {
            using FileStream updateLease = new(Path.Combine(Context.UserWorkspaceSettings.ConfigFile.Directory.FullName, "kubuntu-update.lock"), FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None);
            using IDisposable lease = SettingsLease();
            RefreshSettingsLocked();
            await tools!.GetDataFromBackendAsync();
            HashSet<Guid> selected = Strings(request, "enabled").Select(Guid.Parse).ToHashSet();
            HashSet<Guid> available = tools.GetTools().Select(tool => tool.Id).ToHashSet();
            if (!selected.IsSubsetOf(available)) throw new InvalidOperationException("An enabled tool is not available from the configured server.");
            DesktopSettings.EnabledTools.Clear(); DesktopSettings.EnabledTools.UnionWith(selected);
            if (!DesktopSettings.Save(Log)) throw new IOException("Tool preferences could not be saved.");
            globalFingerprint = GlobalFingerprint();
        }
        if (Flag(request, "update")) await tools.UpdateToolsAsync();
        cancellation.ThrowIfCancellationRequested();
        return new { tools = tools.GetTools().Select(tool => new { tool.Id, tool.Name, tool.Description, tool.Revision, enabled = DesktopSettings.EnabledTools.Contains(tool.Id), path = tools.GetToolPath(tool.Name)?.FullName, settings = tool.Settings }), status = tools.LastStatus };
    }
}
