using System.Diagnostics;
using System.Text.Json;
using EpicGames.Core;
using EpicGames.Horde;
using EpicGames.Perforce;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Logging;
using Serilog;
using UnrealGameSync;
using UnrealGameSyncCmd;
using UnrealGameSyncCmd.Commands;
using UnrealGameSyncCmd.Utils;

namespace KubuntuUgs;

internal sealed partial class BridgeSession : IAsyncDisposable
{
    ServiceProvider? provider;
    ILoggerFactory? loggerFactory;
    Serilog.Core.Logger? serilog;
    GlobalSettingsFile? globals;
    DomainContext? context;
    PerforceMonitor? perforce;
    EventMonitor? events;
    JsonElement connection;
    string directory = "";
    string configuration = "DebugGame";
    bool useBinaries;
    string[] archiveChannelNames = Array.Empty<string>();
    JsonElement pendingRequest;
    string[] editorArguments = Array.Empty<string>();
    List<BaseArchiveChannel> channels = new();
    IReadOnlyList<IArchiveChannel>? monitoredChannels;
    WorkspaceUpdateContext? pendingUpdate;
    string pendingToken = "";
    FileStream? workspaceLease;
    OpenProjectInfo? opened;
    string effectiveApi = "";
    bool needsReopen;
    ToolUpdateMonitor? tools;
    IssueMonitor? issues;
    UserSettings DesktopSettings => (UserSettings)globals!;
    Microsoft.Extensions.Logging.ILogger Log => loggerFactory!.CreateLogger("UGS");
    DomainContext Context => context ?? throw new InvalidOperationException("Open a UGS project first.");

    public async Task<object?> ExecuteAsync(JsonElement request, CancellationToken cancellation)
    {
        string operation = request.GetProperty("operation").GetString() ?? "";
        if (operation == "capabilities") return new { protocol = 2, sourceCore = typeof(WorkspaceUpdate).Assembly.FullName, operations = new[] { "open", "snapshot", "refresh", "configure", "update", "launch", "metadata", "bisect", "cleanScan", "cleanPage", "cleanSelect", "cleanDiscard", "cleanExecute", "cli", "archives", "diagnostics", "sdk", "tools", "login", "p4Login", "discover", "snapshotPlatforms", "issues", "toolRun", "toolLink", "headerChange", "dismissStreamWarning", "switchStream" } };
        if (operation == "p4Login") return await PerforceLoginAsync(request, cancellation);
        if (operation == "discover") return await DiscoverAsync(request, cancellation);
        if (operation == "open") { await OpenAsync(request, cancellation); return Snapshot(); }
        if (operation == "refresh" && Flag(request, "monitorOnly"))
        {
            if (!needsReopen) perforce?.Refresh();
            return null;
        }
        if (operation == "cleanDiscard")
        {
            if (Text(request, "token") == cleanToken) ClearCleanPreview();
            return null;
        }
        RefreshGlobals();
        if (needsReopen && operation is not ("snapshot" or "diagnostics")) throw new InvalidOperationException("The stream/view changed. Reopen this project before another operation.");
        if (operation == "cli") return await CliAsync(request);
        _ = Context;
        switch (operation)
        {
            case "snapshot": return Snapshot();
            case "refresh": perforce!.PendingMaxChanges = Int(request, "count", 100); perforce.Refresh(); return Snapshot();
            case "configure": return await ConfigureAsync(request);
            case "update": return await UpdateAsync(request, cancellation);
            case "launch": return Launch(request);
            case "metadata": return Metadata(request);
            case "bisect": return Bisect(request);
            case "cleanScan": return await ScanCleanAsync(request, cancellation);
            case "cleanPage": return CleanPage(request);
            case "cleanSelect": return CleanSelect(request);
            case "cleanExecute": return await ExecuteCleanAsync(request, cancellation);
            case "archives": channels = await EnumerateArchivesAsync(cancellation); return ArchiveDtos();
            case "diagnostics": return new { directory, configuration, core = typeof(WorkspaceUpdate).Assembly.FullName, runtime = Environment.Version.ToString(), os = System.Runtime.InteropServices.RuntimeInformation.OSDescription, perforce = perforce!.LastStatusMessage, metadata = events!.LastStatusMessage, state = Context.WorkspaceState!.Current, project = Context.ProjectInfo!.ProjectIdentifier };
            case "sdk": return SdkInformation();
            case "tools": return await ToolsAsync(request, cancellation);
            case "login": return await HordeLoginAsync(cancellation);
            case "snapshotPlatforms": return await SnapshotPlatformsAsync(request, cancellation);
            case "issues": return await IssuesAsync(request, cancellation);
            case "toolRun": return await RunToolAsync(request, cancellation);
            case "toolLink": return await ToolLinkAsync(request, cancellation);
            case "headerChange": return await HeaderChangeAsync(request, cancellation);
            case "switchStream": return await SwitchWorkspaceStreamAsync(request, cancellation);
            case "dismissStreamWarning":
                using (new FileStream(Path.Combine(Context.UserWorkspaceSettings!.ConfigFile.Directory.FullName, "kubuntu-update.lock"), FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None))
                    Context.WorkspaceState!.Modify(state => state.StreamSwitched = false);
                return Snapshot();
            default: throw new InvalidOperationException($"Unknown bridge operation: {operation}");
        }
    }

    async Task OpenAsync(JsonElement request, CancellationToken cancellation = default, bool ownsWorkspaceLease = false)
    {
        await DisposeContextAsync();
        string selectedPath = Path.GetFullPath(Text(request, "directory"));
        directory = File.Exists(selectedPath) ? Path.GetDirectoryName(selectedPath)! : selectedPath;
        if (!Directory.Exists(directory)) throw new DirectoryNotFoundException(directory);
        Directory.SetCurrentDirectory(directory);
        using FileStream? openLease = ownsWorkspaceLease ? null : BridgeHost.AcquireCliLease(new[] { "init" });
        connection = request.Clone();
        needsReopen = false;
        configuration = Text(request, "configuration", "DebugGame");
        useBinaries = Flag(request, "binariesEnabled");
        archiveChannelNames = Strings(request, "archiveChannels");
        if (!Enum.TryParse(configuration, out BuildConfig _)) throw new InvalidOperationException("Unsupported editor build configuration.");
        editorArguments = Strings(request, "editorArguments");
        string globalDirectory = Text(request, "globalDirectory", Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), ".config", "UnrealGameSync"));
        Directory.CreateDirectory(globalDirectory);
        serilog = new LoggerConfiguration()
            .WriteTo.Console(outputTemplate: "{Message:lj}{NewLine}")
            .WriteTo.File(Path.Combine(globalDirectory, "kubuntu-ugs-.log"), rollingInterval: RollingInterval.Day, rollOnFileSizeLimit: true, fileSizeLimitBytes: 20 * 1024 * 1024, retainedFileCountLimit: 10)
            .CreateLogger();
        loggerFactory = new Serilog.Extensions.Logging.SerilogLoggerFactory(serilog, false);
        ServiceCollection services = new();
        services.AddLogging(builder => builder.AddSerilog(serilog));
        services.AddSingleton<IAsyncDisposer, AsyncDisposer>();
        string horde = Text(request, "hordeUrl");
        if (horde.Length > 0) services.AddHorde(options => { options.ServerUrl = new Uri(horde); options.AllowAuthPrompt = false; });
        services.AddCloudStorage();
        provider = services.BuildServiceProvider();
        using (IDisposable globalLease = new SettingsLocks(ownsWorkspaceLease ? Array.Empty<string>() : new[] { Path.Combine(globalDirectory, "kubuntu-settings.lock") })) globals = ReadDesktopSettings(new DirectoryReference(globalDirectory));
        UserSelectedProjectSettings selected;
        PerforceSettings baseSettings = RequestedPerforceSettings(request);
        baseSettings.PreferNativeClient = globals.Global.Perforce.UseNativeClient ?? PerforceSyncOptions.DefaultUseNativeLibrary;
        if (Text(request, "clientProject").Length > 0)
        {
            selected = new(baseSettings.ServerAndPort, baseSettings.UserName, UserSelectedProjectType.Client, Text(request, "clientProject"), null);
        }
        else if (File.Exists(selectedPath))
        {
            selected = new(baseSettings.ServerAndPort, baseSettings.UserName, UserSelectedProjectType.Local, null, selectedPath);
        }
        else
        {
            UserWorkspaceSettings saved = UserSettingsUtils.ReadRequiredUserWorkspaceSettings();
            string clientPath = Text(request, "client").Length > 0 ? $"//{Text(request, "client")}{saved.BranchPath}{saved.ProjectPath}" : saved.ClientProjectPath;
            selected = new(Text(request, "server"), Text(request, "user"), UserSelectedProjectType.Client, clientPath, null);
            if (String.IsNullOrEmpty(selected.ServerAndPort)) selected.ServerAndPort = saved.ServerAndPort;
            if (String.IsNullOrEmpty(selected.UserName)) selected.UserName = saved.UserName;
        }
        PerforceSettings effectiveSettings = Utility.OverridePerforceSettings(baseSettings, selected.ServerAndPort, selected.UserName);
        using (IPerforceConnection projectConnection = await PerforceConnection.CreateAsync(effectiveSettings, Log))
        {
            await RequirePerforceLoginAsync(projectConnection, cancellation);
            if (selected.Type == UserSelectedProjectType.Local && Text(request, "client").Length > 0)
            {
                List<WhereRecord> mappings = await projectConnection.WhereAsync(selectedPath, cancellation).Where(mapping => !mapping.Unmap).ToListAsync();
                WhereRecord mapping = mappings.Single();
                selected = new(effectiveSettings.ServerAndPort, effectiveSettings.UserName, UserSelectedProjectType.Client, mapping.ClientFile, mapping.Path);
            }
            opened = await OpenProjectInfo.CreateAsync(projectConnection, selected, DesktopSettings, false, provider.GetRequiredService<ILogger<OpenProjectInfo>>(), cancellation);
        }
        IPerforceConnection p4 = await PerforceConnection.CreateAsync(opened.PerforceSettings, Log);
        context = new DomainContext(opened, p4, globals);
        ProjectInfo project = Context.ProjectInfo!;
        DirectoryReference.CreateDirectory(project.CacheFolder);
        perforce = new PerforceMonitor(Context.PerforceClient!.Settings, project, new Workspace(project.LocalRootPath), opened.LatestProjectConfigFile, project.CacheFolder, opened.LocalConfigFiles, provider);
        string api = Text(request, "apiUrl");
        if (api.Length == 0)
        {
            List<string> projectApi = new();
            ConfigUtils.GetProjectSettings(opened.LatestProjectConfigFile, project.ProjectIdentifier, "ApiUrl", projectApi);
            api = projectApi.LastOrDefault() ?? DeploymentSettings.Instance.ApiUrl ?? "";
        }
        effectiveApi = api.TrimEnd('/');
        string metadataProject = opened.LatestProjectConfigFile.FindSection(project.ProjectIdentifier)?.GetValue("CloudArchivesProjectOverride", "") ?? "";
        metadataProject = metadataProject.Length == 0 ? project.TelemetryProjectIdentifier : PerforceUtils.GetClientOrDepotDirectoryName(metadataProject);
        events = new EventMonitor(effectiveApi.Length == 0 ? null : effectiveApi, metadataProject, Context.UserWorkspaceSettings!.UserName ?? "", provider);
        tools = new ToolUpdateMonitor(p4.Settings, new DirectoryReference(globalDirectory), DesktopSettings, Log, provider);
        issues = new IssueMonitor(effectiveApi.Length == 0 ? null : effectiveApi, Context.UserWorkspaceSettings.UserName ?? "", TimeSpan.FromSeconds(30), provider);
        SynchronizationContext sourceContext = SynchronizationContext.Current!;
        issues.OnIssuesChanged += () => sourceContext.Post(_ => PublishSnapshot(), null);
        issues.Start();
        globalFingerprint = GlobalFingerprint();
        perforce.OnUpdate += () => { events.FilterChanges(perforce.GetChanges().Select(c => c.Number)); PublishSnapshot(); };
        perforce.OnUpdateMetadata += PublishSnapshot;
        perforce.OnStreamChange += () => { needsReopen = true; BridgeHost.Emit("reopenRequired", new { message = "The workspace stream changed. Reopen this workspace before another operation." }); };
        perforce.OnStreamViewChange += () => { needsReopen = true; BridgeHost.Emit("reopenRequired", new { message = "The stream view changed. Reopen this workspace." }); };
        PerforceMonitor monitor = perforce;
        Task? loginCheck = null;
        IPerforceSettings monitorSettings = p4.Settings;
        monitor.OnLoginExpired += () =>
        {
            if (perforce == monitor && (loginCheck == null || loginCheck.IsCompleted))
                loginCheck = CheckMonitorLoginAsync(monitor, monitorSettings);
        };
        events.OnUpdatesReady += () => { events.ApplyUpdates(); PublishSnapshot(); };
        events.Start();
        perforce.IsActive = true;
        perforce.Start();
    }

    Task<CommandContext> CreateContextAsync(string[] args) => CommandContext.CreateAsync(new CommandLineArguments(args), provider!, Log, loggerFactory!, globals!, DesktopSettings, provider!.GetService<IHordeClient>(), provider!.GetService<ICloudStorage>());

    internal object Snapshot()
    {
        DomainContext c = Context;
        events?.ApplyUpdates();
        if (perforce?.AvailableArchiveChannels is { } available && !ReferenceEquals(monitoredChannels, available))
        {
            monitoredChannels = available;
            channels = available.OfType<BaseArchiveChannel>().ToList();
        }
        ConfigFile config = perforce?.LatestProjectConfigFile ?? c.ProjectConfig!;
        ProjectInfo project = c.ProjectInfo!;
        List<ChangesRecord> records = perforce?.GetChanges() ?? new();
        string? archivesUnavailable = ArchivesUnavailableReason();
        List<BaseArchiveChannel> selected = useBinaries && archivesUnavailable == null && ArchiveChangeOverride().Length == 0 ? SelectedChannels() : new();
        List<int> history = selected.Count == 0 ? new() : records.Select(change => change.Number).Order().ToList();
        var changes = records.Select(change =>
        {
            perforce!.TryGetChangeDetails(change.Number, out PerforceChangeDetails? details);
            EventSummary? summary = events?.GetSummaryForChange(change.Number);
            string? missingArchive = selected.FirstOrDefault(channel => ArchiveForChange(channel, change.Number, history) == null)?.Name;
            return new { number = change.Number, user = change.User, client = change.Client, time = change.Time, description = change.Description, links = DescriptionLinks(change.Number, details?.Description ?? change.Description ?? ""), details, summary, missingArchive, investigating = events?.GetInvestigatingUsers(change.Number), bisect = c.WorkspaceState!.Current.BisectChanges.FirstOrDefault(b => b.Change == change.Number) };
        }).ToArray();
        Dictionary<Guid, ConfigObject> buildSteps = DefaultBuildSteps();
        BuildStep[] orderedSteps = buildSteps.Values.Select(step => new BuildStep(step)).OrderBy(step => step.OrderIndex == -1 ? 10000 : step.OrderIndex).ToArray();
        (string? statusPanelColor, string? statusPanelDarkColor) = ReadStatusPanelColors(config, project.ProjectIdentifier);
        return new
        {
            workspace = c.UserWorkspaceSettings,
            project = c.UserProjectSettings,
            projectFile = project.LocalFileName.FullName,
            projectDirectory = project.LocalFileName.Directory.FullName,
            rootDirectory = project.LocalRootPath.FullName,
            projectIdentifier = project.ProjectIdentifier,
            stream = project.StreamName,
            state = c.WorkspaceState!.Current,
            global = globals!.Global,
            globalArchives = DesktopSettings.Archives,
            snapshots = DesktopSettings.Snapshots,
            snapshotHost = DesktopSettings.SnapshotHost,
            snapshotNamespace = DesktopSettings.SnapshotNamespace,
            configuration,
            effectiveConfiguration = EffectiveBuildConfig().ToString(),
            categories = ConfigUtils.GetSyncCategories(config),
            presets = ConfigUtils.GetPresets(config, project.ProjectIdentifier),
            combinedFilter = ReadFilter(),
            buildSteps = orderedSteps,
            projectStepIds = BaseBuildSteps().Keys,
            changes,
            promotedChanges = perforce?.GetPromotedChangeNumbers(),
            serverTimeZoneSeconds = perforce?.ServerTimeZone.TotalSeconds,
            perforceStatus = perforce?.LastStatusMessage,
            metadataStatus = events?.LastStatusMessage,
            archives = ArchiveDtos(),
            archivesUnavailable,
            apiUrl = effectiveApi,
            editorArguments,
            editorArgumentsPrompt = DesktopSettings.EditorArgumentsPrompt,
            editorArgumentRules = EditorRules(),
            excludeChanges = config.GetValues("Options.ExcludeChanges", Array.Empty<string>()),
            message = ReadStatusPanelMessage(config, project.ProjectIdentifier),
            statusPanelColor,
            statusPanelDarkColor,
            headerActions = HeaderActions(config, project.ProjectIdentifier, orderedSteps),
            buildNotifications = BuildNotifications(),
            issues = issues?.GetIssues().ToArray(),
            issueStatus = issues?.LastStatusMessage,
            issueAlerts = IssueAlerts(),
            notificationSettings = new { DesktopSettings.NotifyProjects, DesktopSettings.NotifyUnassignedMinutes, DesktopSettings.NotifyUnacknowledgedMinutes, DesktopSettings.NotifyUnresolvedMinutes },
            latestChangeTypes = LatestTypes()
        };
    }

    void PublishSnapshot()
    {
        try { if (context != null) { if (BridgeHost.ActiveId == null) RefreshGlobals(); BridgeHost.Emit("snapshot", Snapshot()); } }
        catch (Exception error) { BridgeHost.Emit("monitorError", new { message = error.Message }); }
    }

    Dictionary<Guid, ConfigObject> DefaultBuildSteps()
    {
        Dictionary<Guid, ConfigObject> steps = BaseBuildSteps();
        BuildStep.MergeBuildStepObjects(steps, Context.UserProjectSettings!.BuildSteps);
        return steps;
    }

    Dictionary<Guid, ConfigObject> BaseBuildSteps()
    {
        ConfigFile config = perforce?.LatestProjectConfigFile ?? Context.ProjectConfig!;
        FileReference target = ConfigUtils.GetEditorTargetFile(Context.ProjectInfo!, config);
        Dictionary<Guid, ConfigObject> steps = ConfigUtils.GetDefaultBuildStepObjects(Context.ProjectInfo!, target.GetFileNameWithoutAnyExtensions(), EffectiveBuildConfig(), config, UsingEditorArchive());
        BuildStep.MergeBuildStepObjects(steps, config.GetValues("Build.Step", Array.Empty<string>(), Context.ProjectInfo!.ProjectIdentifier).Select(value => new ConfigObject(value)));
        return steps;
    }

    string[] ReadFilter() => SyncFilterUtils.ReadSyncFilter(Context.UserWorkspaceSettings!, Context.UserProjectSettings!, globals!, perforce?.LatestProjectConfigFile ?? Context.ProjectConfig!, Context.ProjectInfo!.ProjectIdentifier);
    bool UsingEditorArchive() => useBinaries && ArchivesUnavailableReason() == null && SelectedChannels().Any(channel => channel.Type == IArchiveChannel.EditorArchiveType && channel.HasAny());
    BuildConfig EffectiveBuildConfig() => UsingEditorArchive() ? BuildConfig.Development : Enum.Parse<BuildConfig>(configuration);
    static string Text(JsonElement element, string key, string fallback = "") => element.TryGetProperty(key, out JsonElement value) && value.ValueKind == JsonValueKind.String ? value.GetString() ?? fallback : fallback;
    static int Int(JsonElement element, string key, int fallback = 0) => element.TryGetProperty(key, out JsonElement value) && value.TryGetInt32(out int number) ? number : fallback;
    static bool Flag(JsonElement element, string key) => element.TryGetProperty(key, out JsonElement value) && value.ValueKind == JsonValueKind.True;
    static string[] Strings(JsonElement element, string key) => element.TryGetProperty(key, out JsonElement value) && value.ValueKind == JsonValueKind.Array ? value.EnumerateArray().Select(item => item.GetString() ?? "").ToArray() : Array.Empty<string>();

    async ValueTask DisposeContextAsync()
    {
        ClearCleanPreview();
        events?.Dispose(); events = null;
        ((IDisposable?)issues)?.Dispose(); issues = null;
        tools?.Dispose(); tools = null;
        perforce?.Dispose(); perforce = null;
        context?.WorkspaceState?.Dispose();
        context?.Dispose(); context = null;
        if (provider != null) await provider.DisposeAsync();
        provider = null;
        loggerFactory?.Dispose(); loggerFactory = null;
        serilog?.Dispose(); serilog = null;
        workspaceLease?.Dispose(); workspaceLease = null;
        channels.Clear(); monitoredChannels = null; pendingUpdate = null; pendingToken = "";
    }
    public ValueTask DisposeAsync() => DisposeContextAsync();
}

internal sealed class DomainContext : IDisposable
{
    public UserWorkspaceSettings UserWorkspaceSettings { get; private set; }
    public UserProjectSettings UserProjectSettings { get; private set; }
    public WorkspaceStateWrapper WorkspaceState { get; }
    public ProjectInfo ProjectInfo { get; }
    public ConfigFile ProjectConfig { get; }
    public IPerforceConnection PerforceClient { get; }
    public DomainContext(OpenProjectInfo opened, IPerforceConnection perforce, GlobalSettingsFile settings)
    {
        UserWorkspaceSettings = opened.WorkspaceSettings;
        WorkspaceState = opened.WorkspaceStateWrapper;
        ProjectInfo = opened.ProjectInfo;
        ProjectConfig = opened.WorkspaceProjectConfigFile;
        PerforceClient = perforce;
        UserProjectSettings = settings.FindOrAddProjectSettings(ProjectInfo, UserWorkspaceSettings, Microsoft.Extensions.Logging.Abstractions.NullLogger.Instance);
    }
    public void Dispose() => PerforceClient.Dispose();
    public void ReplaceSettings(UserWorkspaceSettings workspace, UserProjectSettings project) { UserWorkspaceSettings = workspace; UserProjectSettings = project; }
}
