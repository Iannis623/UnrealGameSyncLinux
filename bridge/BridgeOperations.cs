using System.Diagnostics;
using System.Text.Json;
using EpicGames.Core;
using EpicGames.Perforce;
using UnrealGameSync;
using UnrealGameSyncCmd;
using UnrealGameSyncCmd.Commands;

namespace KubuntuUgs;

internal sealed partial class BridgeSession
{
    async Task<object> ConfigureAsync(JsonElement request)
    {
        using FileStream updateLease = new(Path.Combine(Context.UserWorkspaceSettings.ConfigFile.Directory.FullName, "kubuntu-update.lock"), FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None);
        using IDisposable settingsLease = SettingsLease();
        RefreshSettingsLocked();
        string[] paths = { globals!.File.FullName, Path.Combine(globals.File.Directory.FullName, "UnrealGameSyncV2.ini"), Context.UserWorkspaceSettings.ConfigFile.FullName, Context.UserProjectSettings.ConfigFile.FullName };
        Dictionary<string, byte[]?> backups = paths.Distinct().ToDictionary(path => path, path => File.Exists(path) ? File.ReadAllBytes(path) : null);
        Dictionary<string, byte[]?> written = new();
        var recovery = System.Text.Json.Nodes.JsonNode.Parse(connection.GetRawText())!.AsObject();
        recovery["configuration"] = configuration; recovery["binariesEnabled"] = useBinaries; recovery["editorArguments"] = JsonSerializer.SerializeToNode(editorArguments);
        recovery["archiveChannels"] = JsonSerializer.SerializeToNode(archiveChannelNames);
        try { return await ApplyConfigurationAsync(request, written); }
        catch (Exception original)
        {
            List<string> failures = new();
            foreach (var (path, expected) in written)
            {
                try
                {
                    byte[]? current = File.Exists(path) ? File.ReadAllBytes(path) : null;
                    if (!(expected == null ? current == null : current != null && expected.SequenceEqual(current))) { failures.Add($"{path}: changed by another writer; preserved"); continue; }
                    byte[]? bytes = backups[path];
                    if (bytes == null) { if (File.Exists(path)) File.Delete(path); }
                    else
                    {
                        string temporary = path + ".rollback-" + Guid.NewGuid().ToString("N");
                        try { File.WriteAllBytes(temporary, bytes); File.Move(temporary, path, true); }
                        finally { if (File.Exists(temporary)) File.Delete(temporary); }
                    }
                }
                catch (Exception error) { failures.Add($"{path}: {error.Message}"); }
            }
            try { await OpenAsync(JsonSerializer.SerializeToElement(recovery), ownsWorkspaceLease: true); } catch (Exception error) { failures.Add("Reopen failed: " + error.Message); }
            if (failures.Count > 0) throw new IOException(original.Message + " Settings recovery requires attention: " + String.Join("; ", failures), original);
            throw;
        }
    }

    async Task<object> ApplyConfigurationAsync(JsonElement request, Dictionary<string, byte[]?> written)
    {
        if (request.TryGetProperty("configuration", out JsonElement build))
        {
            string value = build.GetString() ?? "";
            if (!Enum.TryParse(value, out BuildConfig _)) throw new InvalidOperationException("Invalid build configuration.");
            configuration = value;
        }
        if (request.TryGetProperty("editorArguments", out _)) editorArguments = Strings(request, "editorArguments");
        if (request.TryGetProperty("editorArgumentsPrompt", out _)) DesktopSettings.EditorArgumentsPrompt = Flag(request, "editorArgumentsPrompt");
        if (request.TryGetProperty("binariesEnabled", out _)) useBinaries = Flag(request, "binariesEnabled");
        if (request.TryGetProperty("archiveChannels", out _)) archiveChannelNames = Strings(request, "archiveChannels");
        if (request.TryGetProperty("editorArgumentOverrides", out JsonElement argumentRules))
        {
            List<LockableEditorArgument> validated = argumentRules.EnumerateArray().Select(value => new LockableEditorArgument(Text(value, "Name"), Flag(value, "Enabled"))).ToList();
            if (validated.Any(value => value.Name.Length == 0)) throw new InvalidOperationException("Editor argument names cannot be empty.");
            DesktopSettings.EditorArguments.Clear(); DesktopSettings.EditorArguments.AddRange(validated);
            editorArguments = Array.Empty<string>();
        }
        if (request.TryGetProperty("globalFilter", out JsonElement globalFilter)) globals!.Global.Filter = globalFilter.Deserialize<FilterSettings>(BridgeHost.Json) ?? throw new InvalidOperationException("Invalid global filter.");
        if (request.TryGetProperty("workspaceFilter", out JsonElement workspaceFilter)) Context.UserWorkspaceSettings!.Filter = workspaceFilter.Deserialize<FilterSettings>(BridgeHost.Json) ?? throw new InvalidOperationException("Invalid workspace filter.");
        if (request.TryGetProperty("preset", out JsonElement preset))
        {
            string name = preset.GetString() ?? "";
            ConfigFile config = perforce!.LatestProjectConfigFile;
            if (ConfigUtils.GetForceDefaultPreset(config, Context.ProjectInfo!.ProjectIdentifier, out bool forced) && forced && ConfigUtils.GetDefaultPreset(config, Context.ProjectInfo!.ProjectIdentifier, out string required) && name != required) throw new InvalidOperationException("This project enforces its default preset.");
            if (name.Length > 0 && !ConfigUtils.IsPresetAvailable(config, Context.ProjectInfo!.ProjectIdentifier, name)) throw new InvalidOperationException("The preset is not available for this project.");
            Context.UserProjectSettings!.Preset = name;
            Context.UserProjectSettings.PresetSetByUser = true;
            Context.UserWorkspaceSettings!.Preset = name;
        }
        if (request.TryGetProperty("perforceOptions", out JsonElement p4Options))
        {
            bool nativeBefore = globals!.Global.Perforce.UseNativeClient ?? PerforceSyncOptions.DefaultUseNativeLibrary;
            globals.Global.Perforce = p4Options.Deserialize<PerforceSyncOptions>(BridgeHost.Json) ?? throw new InvalidOperationException("Invalid Perforce sync options.");
            if (nativeBefore != (globals.Global.Perforce.UseNativeClient ?? PerforceSyncOptions.DefaultUseNativeLibrary)) needsReopen = true;
        }
        if (request.TryGetProperty("autoResolve", out _)) globals!.Global.AutoResolveConflicts = Flag(request, "autoResolve");
        if (request.TryGetProperty("alwaysClobber", out _)) globals!.Global.AlwaysClobberFiles = Flag(request, "alwaysClobber");
        if (request.TryGetProperty("alwaysDelete", out _)) globals!.Global.AlwaysDeleteFiles = Flag(request, "alwaysDelete");
        if (request.TryGetProperty("buildSteps", out JsonElement stepElements))
        {
            List<ConfigObject> validated = new();
            Dictionary<Guid, ConfigObject> defaults = BaseBuildSteps();
            foreach (JsonElement element in stepElements.EnumerateArray())
            {
                ConfigObject config = new(element.GetString() ?? "");
                if (!new BuildStep(config).IsValid()) throw new InvalidOperationException("A build step is incomplete.");
                Guid id = new BuildStep(config).UniqueId;
                if (defaults.TryGetValue(id, out ConfigObject? baseline))
                {
                    ConfigObject delta = new(); delta.SetValue("UniqueId", id);
                    foreach (var pair in config.Pairs)
                    {
                        if (pair.Key == "UniqueId") continue;
                        string? original = baseline.GetValue(pair.Key, null);
                        bool equal = pair.Key.StartsWith('b') ? String.Equals(original, pair.Value, StringComparison.OrdinalIgnoreCase) : original == pair.Value;
                        if (!equal) delta.SetValue(pair.Key, pair.Value);
                    }
                    if (delta.Pairs.Count > 1) validated.Add(delta);
                }
                else validated.Add(config);
            }
            Context.UserProjectSettings!.BuildSteps.Clear();
            Context.UserProjectSettings.BuildSteps.AddRange(validated);
        }
        if (request.TryGetProperty("archives", out JsonElement archiveSettings))
        {
            var validated = archiveSettings.Deserialize<List<ArchiveSettings>>(BridgeHost.Json) ?? throw new InvalidOperationException("Invalid archive settings.");
            Context.UserProjectSettings!.Archives.Clear(); Context.UserProjectSettings.Archives.AddRange(validated);
        }
        if (request.TryGetProperty("archivesDeactivated", out _)) Context.UserProjectSettings!.ArchivesDeactivated = Flag(request, "archivesDeactivated");
        if (request.TryGetProperty("syncBaseContent", out _)) Context.UserWorkspaceSettings.SyncBaseContent = Flag(request, "syncBaseContent");
        if (request.TryGetProperty("globalArchives", out JsonElement globalArchives))
        {
            var values = globalArchives.Deserialize<List<ArchiveSettings>>(BridgeHost.Json) ?? throw new InvalidOperationException("Invalid global archive settings.");
            DesktopSettings.Archives.Clear(); DesktopSettings.Archives.AddRange(values);
        }
        if (request.TryGetProperty("snapshots", out JsonElement snapshots))
        {
            var values = snapshots.Deserialize<List<SnapshotSettings>>(BridgeHost.Json) ?? throw new InvalidOperationException("Invalid snapshot settings.");
            DesktopSettings.Snapshots.Clear(); DesktopSettings.Snapshots.AddRange(values);
        }
        if (request.TryGetProperty("snapshotHost", out _)) DesktopSettings.SnapshotHost = Text(request, "snapshotHost");
        if (request.TryGetProperty("snapshotNamespace", out _)) DesktopSettings.SnapshotNamespace = Text(request, "snapshotNamespace");
        if (request.TryGetProperty("notificationSettings", out JsonElement notification))
        {
            int Validate(string key) { int value = Int(notification, key, -1); if (value < -1 || value > 65535) throw new InvalidOperationException("Notification minutes must be -1 (disabled) or 0..65535."); return value; }
            DesktopSettings.NotifyProjects.Clear(); DesktopSettings.NotifyProjects.AddRange(Strings(notification, "NotifyProjects"));
            DesktopSettings.NotifyUnassignedMinutes = Validate("NotifyUnassignedMinutes"); DesktopSettings.NotifyUnacknowledgedMinutes = Validate("NotifyUnacknowledgedMinutes"); DesktopSettings.NotifyUnresolvedMinutes = Validate("NotifyUnresolvedMinutes");
        }
        bool HasAny(params string[] keys) => keys.Any(key => request.TryGetProperty(key, out _));
        bool SaveScope(Func<bool> save, params string[] paths)
        {
            if (GlobalFingerprint() != globalFingerprint) throw new IOException("UGS settings changed outside this app while editing. Reopen the settings and retry.");
            bool result = save();
            foreach (string path in paths) written[path] = File.Exists(path) ? File.ReadAllBytes(path) : null;
            globalFingerprint = GlobalFingerprint();
            return result;
        }
        bool globalSaved = !HasAny("globalFilter", "perforceOptions", "autoResolve", "alwaysClobber", "alwaysDelete", "globalArchives", "snapshots", "snapshotHost", "snapshotNamespace", "editorArgumentOverrides", "editorArgumentsPrompt", "notificationSettings") || SaveScope(() => globals!.Save(Log), globals!.File.FullName, Path.Combine(globals.File.Directory.FullName, "UnrealGameSyncV2.ini"));
        bool workspaceSaved = !HasAny("workspaceFilter", "preset", "syncBaseContent") || SaveScope(() => Context.UserWorkspaceSettings!.Save(Log), Context.UserWorkspaceSettings.ConfigFile.FullName);
        bool projectSaved = !HasAny("preset", "buildSteps", "archives", "archivesDeactivated") || SaveScope(() => Context.UserProjectSettings!.Save(Log), Context.UserProjectSettings.ConfigFile.FullName);
        if (!globalSaved || !workspaceSaved || !projectSaved) throw new IOException("UGS settings could not be saved. See the log.");
        if (needsReopen) BridgeHost.Emit("reopenRequired", new { message = "The Perforce transport setting changed. Reconnect this project to apply it." });
        globalFingerprint = GlobalFingerprint();
        await Task.CompletedTask;
        return Snapshot();
    }

    async Task<object> UpdateAsync(JsonElement request, CancellationToken cancellation)
    {
        DomainContext c = Context;
        string mode = Text(request, "mode", "sync");
        if (request.TryGetProperty("binariesEnabled", out _)) useBinaries = Flag(request, "binariesEnabled");
        else if (request.TryGetProperty("binaries", out _)) useBinaries = Flag(request, "binaries");
        if (request.TryGetProperty("archiveChannels", out _)) archiveChannelNames = Strings(request, "archiveChannels");
        if (mode is not ("sync" or "single" or "content" or "build" or "rebuild" or "projectFiles" or "exec")) throw new InvalidOperationException("Invalid update mode.");
        string leaseFile = Path.Combine(c.UserWorkspaceSettings!.RootDir.FullName, ".ugs", "kubuntu-update.lock");
        try { workspaceLease = new FileStream(leaseFile, FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None); }
        catch (IOException) { throw new InvalidOperationException("Another Kubuntu UGS process is updating this workspace."); }
        try
        {
            string[] running = RunningWorkspacePrograms();
            if (running.Length > 0) throw new InvalidOperationException("Close programs running from this workspace before updating: " + String.Join(", ", running));
            WorkspaceUpdateContext updateContext;
            if (Flag(request, "retry"))
            {
                if (Text(request, "conflictToken") != pendingToken || pendingToken.Length == 0) throw new InvalidOperationException("This conflict choice expired; run the update again.");
                updateContext = pendingUpdate ?? throw new InvalidOperationException("There is no pending conflict to retry.");
            }
            else
            {
                int change = Int(request, "change", c.WorkspaceState!.Current.CurrentChangeNumber);
                if (mode is "sync" or "single" or "content")
                {
                    if (Flag(request, "binaries")) channels = await EnumerateArchivesAsync(cancellation);
                    if (request.TryGetProperty("latestType", out _)) change = await ResolveLatestAsync(Text(request, "latestType"), request, cancellation);
                    if (change <= 0) throw new InvalidOperationException("Choose a valid changelist.");
                    BridgeHost.Emit("progress", new { change, text = "Preparing sync…", fraction = 0.0 });
                    if (mode == "sync" && request.TryGetProperty("latestType", out _))
                    {
                        int current = c.WorkspaceState!.Current.CurrentChangeNumber;
                        if (change < current)
                            throw new InvalidOperationException($"The workspace is already synced to CL {current}, which is newer than the latest eligible CL {change}.");
                        int lastSubmitted = perforce!.LastChangeByCurrentUser;
                        if (NeedsEarlierSyncApproval(change, lastSubmitted, Int(request, "approvedTarget", -1), Int(request, "approvedLastSubmitted", -1)))
                            return new { success = false, result = "ConfirmEarlierSync", change, lastSubmitted };
                    }
                }
                WorkspaceUpdateOptions options = mode switch
                {
                    "single" => WorkspaceUpdateOptions.SyncSingleChange,
                    "content" => WorkspaceUpdateOptions.Sync | WorkspaceUpdateOptions.ContentOnly,
                    "build" => WorkspaceUpdateOptions.Build,
                    "exec" => WorkspaceUpdateOptions.Build,
                    "rebuild" => WorkspaceUpdateOptions.Build | WorkspaceUpdateOptions.Clean,
                    "projectFiles" => WorkspaceUpdateOptions.GenerateProjectFiles,
                    _ => WorkspaceUpdateOptions.Sync
                };
                options |= WorkspaceUpdateContext.GetOptionsFromConfig(globals!.Global, c.UserWorkspaceSettings);
                if ((options & (WorkspaceUpdateOptions.Sync | WorkspaceUpdateOptions.SyncSingleChange)) != 0) options |= WorkspaceUpdateOptions.RemoveFilteredFiles;
                if (Flag(request, "generateProjectFiles")) options |= WorkspaceUpdateOptions.GenerateProjectFiles;
                if (Flag(request, "build")) options |= WorkspaceUpdateOptions.Build;
                if (Flag(request, "clean")) options |= WorkspaceUpdateOptions.Clean;
                if (Flag(request, "scheduled")) options |= WorkspaceUpdateOptions.ScheduledBuild;
                if (Flag(request, "refilter")) options |= WorkspaceUpdateOptions.Refilter;
                if (Flag(request, "clobber")) options |= WorkspaceUpdateOptions.Clobber;
                if (Flag(request, "importSnapshots")) options |= WorkspaceUpdateOptions.ImportSnapshots;
                if (mode == "sync" && DesktopSettings.Snapshots.Count > 0) options |= WorkspaceUpdateOptions.ImportSnapshots;
                if (mode is "sync" or "content" && globals.Global.Perforce.UseFastSync == true) options |= WorkspaceUpdateOptions.FastSync;
                if (mode == "sync") options |= WorkspaceUpdateOptions.SyncArchives;
                if (c.UserWorkspaceSettings.SyncBaseContent && c.ProjectInfo!.IsUEFNProject) options |= WorkspaceUpdateOptions.SyncBaseContent;
                HashSet<Guid>? customSteps = Strings(request, "steps").Select(Guid.Parse).ToHashSet();
                Dictionary<Guid, ConfigObject> knownSteps = DefaultBuildSteps();
                List<ConfigObject> userSteps = c.UserProjectSettings!.BuildSteps.ToList();
                if (mode == "exec")
                {
                    string program = Text(request, "program");
                    if (!Path.IsPathFullyQualified(program)) throw new InvalidOperationException("Automation commands require an absolute Linux executable path.");
                    Guid id = Guid.NewGuid(); ConfigObject step = new();
                    step.SetValue("UniqueId", id); step.SetValue("Type", "Other"); step.SetValue("Description", "Run automation command"); step.SetValue("StatusText", "Running command"); step.SetValue("FileName", program); step.SetValue("Arguments", Text(request, "arguments")); step.SetValue("WorkingDir", c.ProjectInfo!.LocalRootPath.FullName); step.SetValue("bUseLogWindow", true);
                    knownSteps[id] = step; userSteps.Add(step); customSteps.Clear(); customSteps.Add(id);
                }
                if (!customSteps.IsSubsetOf(knownSteps.Keys)) throw new InvalidOperationException("A selected build-step identifier is not configured for this project.");
                updateContext = new WorkspaceUpdateContext(provider!, DesktopSettings, c.UserWorkspaceSettings, c.UserProjectSettings, change, options, EffectiveBuildConfig(), ReadFilter(), userSteps, customSteps);
                updateContext.ProjectConfigFile = c.ProjectConfig;
                updateContext.ProjectStreamFilter = opened!.WorkspaceProjectStreamFilter;
                if (options.HasFlag(WorkspaceUpdateOptions.ImportSnapshots)) { updateContext.Snapshots.AddRange(DesktopSettings.Snapshots); updateContext.SnapshotHost = DesktopSettings.SnapshotHost; updateContext.SnapshotNamespace = DesktopSettings.SnapshotNamespace; }
                updateContext.PerforceSyncOptions = globals.Global.Perforce;
                updateContext.AdditionalPathsToSync = ConfigUtils.GetAdditionalPathsToSync(updateContext.ProjectConfigFile);
                updateContext.BaseContentPaths = ConfigUtils.GetBaseContentPaths(updateContext.ProjectConfigFile, c.ProjectInfo!.ProjectIdentifier);
                if (Flag(request, "binaries")) await SelectArchivesAsync(request, updateContext, cancellation);
                else if (options.HasFlag(WorkspaceUpdateOptions.SyncArchives)) foreach (string type in channels.Select(channel => channel.Type).Concat(c.WorkspaceState!.Current.ExpandedArchiveTypes).Distinct()) updateContext.ArchiveTypeToArchive[type] = null;
                foreach (Guid id in customSteps)
                {
                    BuildStep step = new(knownSteps[id]);
                    if (step.ToolId == Guid.Empty) continue;
                    await tools!.GetDataFromBackendAsync();
                    string toolName = tools.GetToolName(step.ToolId) ?? throw new InvalidOperationException("The build step references an unavailable tool.");
                    DirectoryReference toolPath = tools.GetToolPath(toolName) ?? throw new InvalidOperationException($"Install tool '{toolName}' before running this step.");
                    updateContext.AdditionalVariables["ToolDir"] = toolPath.FullName;
                }
                pendingUpdate = updateContext;
                pendingToken = Guid.NewGuid().ToString("N");
                pendingRequest = request.Clone();
            }
            foreach (string path in Strings(request, "deleteFiles"))
            {
                if (!updateContext.DeleteFiles.ContainsKey(path)) throw new InvalidOperationException("The deletion choice is not part of the pending update.");
                updateContext.DeleteFiles[path] = true;
            }
            foreach (string path in Strings(request, "clobberFiles"))
            {
                if (!updateContext.ClobberFiles.ContainsKey(path)) throw new InvalidOperationException("The clobber choice is not part of the pending update.");
                updateContext.ClobberFiles[path] = true;
            }
            if (globals!.Global.AlwaysDeleteFiles) foreach (string path in updateContext.DeleteFiles.Keys.ToArray()) updateContext.DeleteFiles[path] = true;
            if (globals.Global.AlwaysClobberFiles) foreach (string path in updateContext.ClobberFiles.Keys.ToArray()) updateContext.ClobberFiles[path] = true;
            // Desktop/IDE launch is a Linux adapter after successful core execution.
            updateContext.Options &= ~(WorkspaceUpdateOptions.OpenSolutionAfterSync | WorkspaceUpdateOptions.RunAfterSync);
            WorkspaceUpdate update = new(updateContext);
            using CancellationTokenSource progressStop = new();
            bool syncing = (updateContext.Options & (WorkspaceUpdateOptions.Sync | WorkspaceUpdateOptions.SyncSingleChange)) != 0;
            Task progress = ReportProgressAsync(update, syncing ? updateContext.ChangeNumber : 0, progressStop.Token);
            WorkspaceUpdateResult result;
            string message;
            try { (result, message) = await update.ExecuteAsync(c.PerforceClient!.Settings, c.ProjectInfo!, c.WorkspaceState!, Log, cancellation); }
            catch (OperationCanceledException) { result = WorkspaceUpdateResult.Canceled; message = "Cancelled."; }
            finally { progressStop.Cancel(); await progress; }
            c.WorkspaceState!.Modify(state => { state.ResetForProject(c.ProjectInfo!); state.SetLastSyncState(result, updateContext, message); if (result == WorkspaceUpdateResult.Canceled) state.LastSyncEditorArchive = "0"; });
            bool success = result == WorkspaceUpdateResult.Success;
            if (success)
            {
                if ((updateContext.Options & WorkspaceUpdateOptions.Sync) != 0) events?.PostEvent(updateContext.ChangeNumber, EventType.Syncing);
                if ((updateContext.Options & WorkspaceUpdateOptions.Build) != 0) events?.PostEvent(updateContext.ChangeNumber, EventType.Compiles);
                pendingUpdate = null; pendingToken = "";
            }
            else if (result is WorkspaceUpdateResult.FailedToCompile or WorkspaceUpdateResult.FailedToCompileWithCleanWorkspace) events?.PostEvent(updateContext.ChangeNumber, EventType.DoesNotCompile);
            perforce?.Refresh();
            JsonElement after = Flag(request, "retry") ? pendingRequest : request;
            return new { success, result, message, change = syncing ? updateContext.ChangeNumber : 0, conflictToken = pendingToken, deleteFiles = updateContext.DeleteFiles, clobberFiles = updateContext.ClobberFiles, state = c.WorkspaceState.Current, launch = success && Flag(after, "runAfter") ? Launch(after) : null, openIde = success && Flag(after, "openIdeAfter") };
        }
        finally { workspaceLease?.Dispose(); workspaceLease = null; }
    }

    internal static bool NeedsEarlierSyncApproval(int target, int lastSubmitted, int approvedTarget, int approvedLastSubmitted) =>
        target < lastSubmitted && (target != approvedTarget || lastSubmitted != approvedLastSubmitted);

    static async Task ReportProgressAsync(WorkspaceUpdate update, int change, CancellationToken cancellation)
    {
        try
        {
            while (!cancellation.IsCancellationRequested)
            {
                Tuple<string, float> progress = update.CurrentProgress;
                BridgeHost.Emit("progress", new { change, text = progress.Item1, fraction = Single.IsFinite(progress.Item2) ? Math.Clamp(progress.Item2, 0.0f, 1.0f) : 0.0f });
                await Task.Delay(200, cancellation);
            }
        }
        catch (OperationCanceledException) { }
    }

    object Launch(JsonElement request)
    {
        BuildConfig build = EffectiveBuildConfig();
        FileReference receiptFile = ConfigUtils.GetEditorReceiptFile(Context.ProjectInfo!, perforce!.LatestProjectConfigFile, build);
        if (!ConfigUtils.TryReadEditorReceipt(Context.ProjectInfo!, receiptFile, out TargetReceipt? receipt) || String.IsNullOrEmpty(receipt.Launch) || !File.Exists(receipt.Launch)) throw new InvalidOperationException($"Build the editor or sync matching binaries first. Missing launch receipt/executable: {receiptFile}");
        List<string> arguments = new();
        if (Context.ProjectInfo!.LocalFileName.HasExtension(".uproject")) arguments.Add(Context.ProjectInfo.LocalFileName.FullName);
        if (build is BuildConfig.Debug or BuildConfig.DebugGame) arguments.Add("-debug");
        arguments.AddRange(EditorRules().Where(rule => rule.Enabled).Select(rule => rule.Name));
        arguments.AddRange(Strings(request, "extraArguments"));
        List<string> defaults = new();
        ConfigUtils.GetProjectSettings(perforce.LatestProjectConfigFile, Context.ProjectInfo!.ProjectIdentifier, "DefaultEditorArgument", defaults);
        foreach (string definition in defaults)
            if (LockableEditorArgument.TryParseConfigEntry(definition, out LockableEditorArgument? value) && value.Locked) { arguments.RemoveAll(argument => argument == value.Name); if (value.Enabled) arguments.Add(value.Name); }
        return new { executable = receipt.Launch, arguments, directory = Context.ProjectInfo!.LocalRootPath.FullName, prompt = DesktopSettings.EditorArgumentsPrompt };
    }

    string[] RunningWorkspacePrograms()
    {
        string root = Context.ProjectInfo.LocalRootPath.FullName.TrimEnd(Path.DirectorySeparatorChar) + Path.DirectorySeparatorChar;
        List<string> names = new();
        foreach (Process process in Process.GetProcesses())
        {
            using (process)
            {
                if (process.Id == Environment.ProcessId) continue;
                try
                {
                    string? file = process.MainModule?.FileName;
                    if (file?.StartsWith(root, OperatingSystem.IsWindows() ? StringComparison.OrdinalIgnoreCase : StringComparison.Ordinal) == true) names.Add($"{process.ProcessName} ({process.Id})");
                }
                catch (Exception error) when (error is System.ComponentModel.Win32Exception or InvalidOperationException or NotSupportedException) { }
            }
        }
        return names.ToArray();
    }

    object Metadata(JsonElement request)
    {
        int change = Int(request, "change");
        if (change <= 0) throw new InvalidOperationException("Select a changelist.");
        if (effectiveApi.Length == 0) throw new InvalidOperationException("No metadata service is configured for this project.");
        switch (Text(request, "action"))
        {
            case "comment": events!.PostComment(change, Text(request, "text")); break;
            case "investigate": events!.StartInvestigating(change); break;
            case "resolve": events!.FinishInvestigating(change); break;
            default:
                if (!Enum.TryParse(Text(request, "action"), out EventType type)) throw new InvalidOperationException("Invalid metadata event.");
                events!.PostEvent(change, type); break;
        }
        events!.ApplyUpdates();
        return new { queued = true, status = events.LastStatusMessage };
    }

    object Bisect(JsonElement request)
    {
        int[] changes = request.GetProperty("changes").EnumerateArray().Select(item => item.GetInt32()).ToArray();
        if (changes.Any(change => change <= 0)) throw new InvalidOperationException("Invalid bisect change.");
        string action = Text(request, "state", "Include");
        Context.WorkspaceState!.Modify(state =>
        {
            if (action == "Clear") state.BisectChanges.Clear();
            else foreach (int change in changes) state.SetBisectState(change, Enum.Parse<BisectState>(action));
        });
        return Snapshot();
    }

    async Task<object> CliAsync(JsonElement request)
    {
        string[] args = Strings(request, "arguments");
        if (args.Length == 0) return CommandsFactory.GetCommands().Select(command => new { command.Name, command.Brief, command.Usage }).ToArray();
        // Use exact linked command implementations, without shell dispatch or a version-dependent text parser.
        CommandInfo info = CommandsFactory.GetCommands().FirstOrDefault(command => String.Equals(command.Name, args[0], StringComparison.OrdinalIgnoreCase)) ?? throw new InvalidOperationException("Unknown UGS command.");
        CommandLineArguments arguments = new(args.Skip(1).ToArray());
        string cwd = Text(request, "directory", directory);
        Directory.SetCurrentDirectory(cwd);
        using FileStream? lease = BridgeHost.AcquireCliLease(args);
        using IDisposable settingsLease = SettingsLease();
        RefreshSettingsLocked();
        if (provider == null) throw new InvalidOperationException("Use the workspace initialization dialog or initialize UGS before opening this session.");
        if (info.Type == typeof(InitCommand)) await InitCommand.ExecuteAsync(Log, arguments, loggerFactory!, null);
        else if (info.Type == typeof(ClientsCommand)) await ClientsCommand.ExecuteAsync(Log, arguments, loggerFactory!);
        else
        {
            using CommandContext commandContext = await CreateContextAsync(args.Skip(1).ToArray());
            if (Activator.CreateInstance(info.Type) is not UnrealGameSyncCmd.Command command) throw new InvalidOperationException("This administrative command must be run in the configured terminal.");
            await command.ExecuteAsync(commandContext);
        }
        return new { completed = true, requiresReopen = true };
    }
}
